"""TriageAgent —— 案件分级 & 风险分诊（SPEC 1.2.2 / 1.3.2）

职责：
- 案件类型归类（民事/商事/劳动/刑事/行政…）
- 强制人工业务识别（SPEC 1.2.2：刑事、重大并购、投融资、破产清算、出庭等 → 零自动化交付）
- 风险等级初判（low/medium/high/critical）

规则优先（确定性），LLM 仅做类型归类辅助；规则命中 force_manual 一票否决自动化。
"""

from __future__ import annotations

from backend.app.agents.base import AgentContext, BaseAgent
from backend.app.agents.state import mark_done

# SPEC 1.2.2 强制人工业务关键词（一票否决）
FORCE_MANUAL_KEYWORDS = [
    "刑事",
    "犯罪",
    "侦查",
    "审查起诉",
    "并购",
    "重大资产重组",
    "投融资",
    "破产清算",
    "破产重整",
    "出庭",
    "开庭",
    "诉讼代理",
    "线下调解",
    "谈判",
    "法律意见书",
    "合规报告",
    "签字",
    "签章",
]

RISK_LEVELS = ["low", "medium", "high", "critical"]

# 风险分级关键词（按严重度从高到低匹配；语义依据：权利灭失/人身自由/重大财产 → critical）
CRITICAL_KEYWORDS = [
    "诈骗",
    "刑事责任",
    "拘留",
    "逮捕",
    "丧失胜诉权",
    "时效届满",
    "超过三年",
    "破产",
    "并购",
    "重大资产重组",
]
HIGH_KEYWORDS = [
    "违法解除",
    "二倍工资",
    "欺诈",
    "撤销",
    "股东",
    "共同债务",
    "可得利益",
    "预期损失",
    "赔偿金",
]
MEDIUM_KEYWORDS = ["解除", "违约", "赔偿", "争议", "催告", "拖欠"]


class TriageAgent(BaseAgent):
    name = "TriageAgent"
    description = "案件分级 & 风险分诊"
    complexity = "mid"
    sensitivity = "internal"
    timeout_seconds = 90

    def input_keys(self) -> list[str]:
        return ["case_id", "intake_result", "client_input"]

    def run(self, state: dict, ctx: AgentContext) -> dict:
        intake = state.get("intake_result") or {}
        case_type = intake.get("case_type", "")
        demands = " ".join(intake.get("demands", []) or [])
        summary = intake.get("summary", "")
        text = f"{case_type} {demands} {summary}"

        # 强制人工一票否决（规则确定性判定，不依赖模型）
        force_manual_hits = [kw for kw in FORCE_MANUAL_KEYWORDS if kw in text]

        # 类型归类（LLM 辅助，规则兜底）
        category = case_type or "其他"
        degraded = False
        if not case_type:
            classified = self.llm_json_optional(
                "对以下案件做类型归类，输出 JSON："
                '{"category": "民事/商事/劳动/刑事/行政/其他之一", "risk_level": "low/medium/high/critical之一"}\n\n'
                f"案件信息：{text[:2000]}"
            )
            degraded = classified is None
            category = (classified or {}).get("category", "其他")

        # 风险等级：规则从高到低匹配（语义依据见各关键词表）
        risk_level = "medium"
        if any(kw in text for kw in CRITICAL_KEYWORDS):
            risk_level = "critical"
        elif any(kw in text for kw in HIGH_KEYWORDS):
            risk_level = "high"
        elif any(kw in text for kw in MEDIUM_KEYWORDS):
            risk_level = "medium"
        else:
            risk_level = "low"
        if force_manual_hits and risk_level != "critical":
            risk_level = "high"

        result = {
            "category": category,
            "risk_level": risk_level if risk_level in RISK_LEVELS else "medium",
            "force_manual": bool(force_manual_hits),
            "force_manual_hits": force_manual_hits,
            "auto_capable": not force_manual_hits,  # 强制人工 → 零自动化交付（SPEC 1.2.2）
            "llm_degraded": degraded,
            "done": True,
        }
        return {**mark_done(state, self.name), "triage_result": result, "force_manual": bool(force_manual_hits)}
