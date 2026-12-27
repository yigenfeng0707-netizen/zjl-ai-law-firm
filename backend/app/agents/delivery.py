"""DeliveryAgent —— 终审后标准化交付（SPEC 1.3.2）

职责：
- 仅在律师终审 approved 后执行（铁律⑤：禁绕过律师终审交付）
- 生成交付记录（交付物清单 + 终审溯源）
- 免责声明随交付物固化（铁律①）

双重校验：gate_passed 必须为 True 且 lawyer action 必须为 approved，缺一不可。
"""

from __future__ import annotations

from backend.app.agents.base import AgentContext, BaseAgent
from backend.app.agents.state import mark_done
from backend.app.core.utils import gen_id, utcnow
from backend.app.disclaimer import AI_EXPLICIT_LABEL, AI_IMPLICIT_METADATA


class DeliveryAgent(BaseAgent):
    name = "DeliveryAgent"
    description = "终审后标准化交付"
    complexity = "low"
    sensitivity = "secret"
    timeout_seconds = 60
    max_retries = 0

    def input_keys(self) -> list[str]:
        return ["case_id", "draft_result", "gate_result", "lawyer_result", "lawyer_decision"]

    def run(self, state: dict, ctx: AgentContext) -> dict:
        gate = state.get("gate_result") or {}
        lawyer = state.get("lawyer_result") or {}
        draft = state.get("draft_result") or {}

        # 铁律④：禁绕过质量门禁交付
        if not gate.get("passed"):
            raise ValueError(f"质量门禁未通过，禁止交付（failed: {gate.get('failed_gates')}）")
        # 铁律⑤：禁绕过律师终审交付
        if lawyer.get("action") != "approved":
            raise ValueError(f"律师未终审通过（action={lawyer.get('action')}），禁止交付")

        delivery_id = gen_id("dlv_")
        result = {
            "delivery_id": delivery_id,
            "case_id": state["case_id"],
            "items": [
                {
                    "type": draft.get("doc_type", "document"),
                    "content": draft.get("content", ""),
                    "template_code": draft.get("template_code"),
                    "disclaimer": True,
                    "ai_label": AI_EXPLICIT_LABEL,
                    "ai_metadata": dict(AI_IMPLICIT_METADATA),
                },
            ],
            "reviewer_id": lawyer.get("reviewer_id"),
            "reviewer_comments": lawyer.get("comments", ""),
            "gate_passed": True,
            "ai_label": AI_EXPLICIT_LABEL,
            "ai_metadata": dict(AI_IMPLICIT_METADATA),
            "delivered_at": utcnow().isoformat(),
            "done": True,
        }
        return {**mark_done(state, self.name), "delivery_result": result}
