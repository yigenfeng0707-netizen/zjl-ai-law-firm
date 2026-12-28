"""RiskAgent —— 全维度风险识别 & 等级判定（SPEC 1.3.2）

职责：
- 规则引擎：风险规则库匹配（确定性，保证召回率基线）
- LLM 深度分析：规则未覆盖的风险（高端推理档）
- 输出风险清单：severity + 依据（法条溯源）+ 整改建议

硬指标（SPEC 1.2.3）：关键风险召回率 ≥98%，高风险漏判 0 容忍 ——
规则命中为下限，LLM 补充结果同样必须绑定依据。
"""

from __future__ import annotations

import re

from sqlalchemy import or_, select

from backend.app.agents.base import AgentContext, BaseAgent
from backend.app.agents.state import mark_done
from backend.app.models import RiskRule

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}


class RiskAgent(BaseAgent):
    name = "RiskAgent"
    description = "全维度风险识别 & 等级判定"
    complexity = "high"  # 高复杂度（SPEC 1.3.5 风险分析）
    sensitivity = "internal"
    timeout_seconds = 300

    def input_keys(self) -> list[str]:
        return ["case_id", "intake_result", "fact_result", "client_input"]

    def run(self, state: dict, ctx: AgentContext) -> dict:
        intake = state.get("intake_result") or {}
        fact = state.get("fact_result") or {}
        raw_text = state.get("client_input", {}).get("description", "") + "\n" + intake.get("summary", "")
        materials = " ".join(intake.get("materials", []) or [])
        full_text = f"{raw_text}\n{materials}"

        # ---- 第一层：规则引擎（确定性） ----
        rule_hits: list[dict] = []
        rules = ctx.db.execute(
            select(RiskRule).where(
                RiskRule.enabled.is_(True),
                or_(RiskRule.status.is_(None), RiskRule.status == "published"),
            )
        ).scalars()
        for rule in rules:
            if self._match(rule.pattern, full_text, intake):
                rule_hits.append(
                    {
                        "code": rule.code,
                        "name": rule.name,
                        "severity": rule.severity,
                        "suggestion": rule.suggestion,
                        "law_ref": rule.law_ref,
                        "source": "risk_rule",
                        "source_id": rule.id,
                    }
                )

        # ---- 第二层：LLM 深度分析（必须绑定依据） ----
        llm_risks: list[dict] = []
        analysis = self.llm_json_optional(
            "对以下案件进行全维度法律风险识别。每条风险必须给出依据（法条/事实出处）。\n\n"
            f"案件材料：{full_text[:5000]}\n"
            f"已识别事实：{[f.get('action') for f in (fact.get('facts') or [])[:10]]}\n\n"
            "输出 JSON：{"
            '"risks": [{"name": "风险名称", "severity": "low/medium/high/critical", '
            '"analysis": "风险分析", "suggestion": "整改建议", '
            '"basis": "依据（法条或事实，禁止无依据）"}]'
            "}"
        )
        degraded = analysis is None
        for r in (analysis or {}).get("risks") or []:
            if not r.get("basis"):
                continue  # 无依据风险一律剔除（铁律③）
            llm_risks.append(
                {
                    "code": None,
                    "name": r.get("name", "未命名风险"),
                    "severity": r.get("severity", "medium"),
                    "analysis": r.get("analysis", ""),
                    "suggestion": r.get("suggestion", ""),
                    "law_ref": r.get("basis"),
                    "source": "llm_analysis",
                    "source_id": None,
                }
            )

        all_risks = rule_hits + llm_risks
        all_risks.sort(key=lambda r: SEVERITY_ORDER.get(r["severity"], 9))

        top_severity = all_risks[0]["severity"] if all_risks else "low"
        result = {
            "risks": all_risks,
            "rule_hit_count": len(rule_hits),
            "llm_risk_count": len(llm_risks),
            "top_severity": top_severity,
            "risk_level": top_severity,
            "llm_degraded": degraded,
            "done": True,
        }
        return {**mark_done(state, self.name), "risk_result": result}

    @staticmethod
    def _match(pattern: str, text: str, intake: dict) -> bool:
        """规则匹配：语义描述型规则用关键词集合，全部命中才算"""
        # 提取 pattern 中的「」关键词
        keywords = re.findall(r"「([^」]+)」", pattern)
        if not keywords:
            return False
        if "全文未出现" in pattern:
            # 负向规则：所有关键词都不出现
            return all(kw not in text for kw in keywords)
        if "未包含" in pattern or "未订立" in pattern or "超过" in pattern:
            return all(kw in text for kw in keywords)
        return all(kw in text for kw in keywords)
