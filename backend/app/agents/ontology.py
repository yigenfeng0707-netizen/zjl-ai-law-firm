"""OntologyAgent —— 法律本体映射解析（SPEC 1.3.3）

职责：
- 将案件事实/诉求中的术语映射到标准化本体编码
- 未映射术语 → 进入人工澄清清单，严禁 AI 自定义法律术语（本体约束）

映射以本体库为准（确定性优先），LLM 仅做候选召回，最终映射必须命中本体库。
"""

from __future__ import annotations

from backend.app.agents.base import AgentContext, BaseAgent
from backend.app.agents.state import mark_done
from backend.app.knowledge.ontology import OntologyLibrary


class OntologyAgent(BaseAgent):
    name = "OntologyAgent"
    description = "法律本体映射解析"
    complexity = "low"
    sensitivity = "internal"
    timeout_seconds = 90

    def input_keys(self) -> list[str]:
        return ["case_id", "intake_result", "fact_result"]

    def run(self, state: dict, ctx: AgentContext) -> dict:
        intake = state.get("intake_result") or {}
        fact = state.get("fact_result") or {}

        # 候选术语：只取短语级候选（≤15 字符），整句/长描述不进映射（映射目标是术语不是句子）
        candidates: set[str] = set()
        raw_candidates: set[str] = set()
        for p in intake.get("parties", []) or []:
            raw_candidates.add(p)
        if intake.get("case_type"):
            raw_candidates.add(intake["case_type"])
        for d in intake.get("demands", []) or []:
            raw_candidates.add(d)
        for f in fact.get("facts", []) or []:
            if f.get("subject"):
                raw_candidates.add(f["subject"])
            if f.get("action"):
                raw_candidates.add(f["action"])
        for t in raw_candidates:
            t = (t or "").strip()
            if t and len(t) <= 15:
                candidates.add(t)

        # LLM 召回标准化术语（仅候选，最终以本体库命中为准）
        degraded = False
        if candidates:
            recalled = self.llm_json_optional(
                "将以下案件术语归一化为标准化法律术语（每词一个最接近的标准术语）。\n\n"
                f"术语列表：{sorted(candidates)}\n\n"
                '输出 JSON：{"mappings": {"原术语": "标准化术语"}}'
            )
            degraded = recalled is None
            normalized = ((recalled or {}).get("mappings") or {})
        else:
            normalized = {}

        # 强制映射到本体库（AI 不得自定义术语）
        lib = OntologyLibrary(ctx.db)
        terms = set(normalized.values()) | {c for c in candidates if c in {e.name for e in lib.list_by_category("party")}}
        mapped, unmapped = lib.map_terms(sorted(set(normalized.values()) | candidates))

        result = {
            "mapped": mapped,                # {术语: ONT_XXX}
            "unmapped": unmapped,            # 未命中本体 → 人工澄清
            "clarification_needed": bool(unmapped),
            "normalized_terms": normalized,
            "llm_degraded": degraded,
            "done": True,
        }
        return {**mark_done(state, self.name), "ontology_result": result}
