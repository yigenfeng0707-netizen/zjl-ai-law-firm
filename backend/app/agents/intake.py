"""IntakeAgent —— 需求采集 & 信息核验（SPEC 1.3.2）

职责：
- 从客户输入抽取结构化委托需求（案由、对方当事人、诉求、材料清单）
- 信息完整性核验：缺项生成补件问题清单（禁止基于残缺信息推进）
- 输出 intake_result：{summary, case_type, parties, demands, materials, missing_info}
"""

from __future__ import annotations

from backend.app.agents.base import AgentContext, BaseAgent
from backend.app.agents.state import mark_done

REQUIRED_INFO = ["case_type", "opposing_party", "demands", "facts"]


class IntakeAgent(BaseAgent):
    name = "IntakeAgent"
    description = "需求采集 & 信息核验"
    complexity = "mid"
    sensitivity = "internal"
    timeout_seconds = 90

    def input_keys(self) -> list[str]:
        return ["case_id", "client_input"]

    def run(self, state: dict, ctx: AgentContext) -> dict:
        client_input = state.get("client_input") or {}
        description = client_input.get("description", "")

        extracted = self.llm_json_optional(
            "从以下客户委托描述中抽取结构化信息。\n\n"
            f"客户描述：{description}\n\n"
            "输出 JSON：{"
            '"case_type": "案由（如 劳动合同纠纷/合同纠纷/侵权纠纷）",'
            '"opposing_party": "对方当事人名称或描述",'
            '"demands": ["客户诉求列表"],'
            '"facts": "关键事实摘要",'
            '"parties": ["全部当事人"],'
            '"materials": ["客户已提供材料"],'
            '"missing_info": ["缺失的关键信息"]'
            "}"
        )

        degraded = extracted is None
        if degraded:
            # 失败安全：LLM 不可用时不编造字段，按信息不全转补件/人工
            extracted = {
                "case_type": "",
                "opposing_party": "",
                "demands": [],
                "facts": description[:500],
                "parties": [],
                "materials": [],
                "missing_info": list(REQUIRED_INFO),
            }
        # 信息核验：缺项必须生成补件清单，不得静默推进
        missing = list(extracted.get("missing_info") or [])
        for key in REQUIRED_INFO:
            if not extracted.get(key):
                missing.append(key)

        result = {
            "summary": extracted.get("facts", ""),
            "case_type": extracted.get("case_type", ""),
            "opposing_party": extracted.get("opposing_party", ""),
            "parties": extracted.get("parties", []),
            "demands": extracted.get("demands", []),
            "materials": extracted.get("materials", []),
            "missing_info": missing,
            "complete": not missing,
            "llm_degraded": degraded,
            "done": True,
        }
        return {**mark_done(state, self.name), "intake_result": result}
