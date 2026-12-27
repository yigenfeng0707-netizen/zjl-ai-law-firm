"""LawyerDeskAgent —— 律师审批工作台数据整合（SPEC 1.3.2）

职责：
- 汇总案件全部上游结果（事实/时间轴/风险/检索/草稿/对抗/门禁）为审批包
- 记录律师终审决定（approved/rejected + 必填批注 + 终审人）
- 铁律⑤：未终审不得交付 —— 本 Agent 是交付前最后一道人工闸门

编排层在 delivery 前设置 interrupt，律师审批动作由 API 写入 state 后恢复执行。
"""

from __future__ import annotations

from backend.app.agents.base import AgentContext, BaseAgent
from backend.app.agents.state import mark_done
from backend.app.core.utils import utcnow


class LawyerDeskAgent(BaseAgent):
    name = "LawyerDeskAgent"
    description = "律师审批工作台数据整合"
    complexity = "low"
    sensitivity = "secret"  # 审批包含涉密材料
    timeout_seconds = 90
    max_retries = 0

    def input_keys(self) -> list[str]:
        return [
            "case_id",
            "intake_result",
            "fact_result",
            "research_result",
            "risk_result",
            "draft_result",
            "redteam_result",
            "gate_result",
            "lawyer_decision",
        ]

    def run(self, state: dict, ctx: AgentContext) -> dict:
        decision = state.get("lawyer_decision")

        # 无终审决定 → 生成审批包，等待律师（interrupt 点）
        if not decision:
            package = {
                "case_id": state["case_id"],
                "intake": state.get("intake_result"),
                "facts": (state.get("fact_result") or {}).get("facts"),
                "timeline": (state.get("fact_result") or {}).get("timeline"),
                "research_report": (state.get("research_result") or {}).get("report"),
                "risks": (state.get("risk_result") or {}).get("risks"),
                "draft": (state.get("draft_result") or {}).get("content"),
                "redteam": {
                    "attacks": (state.get("redteam_result") or {}).get("attacks"),
                    "missing_evidence": (state.get("redteam_result") or {}).get("missing_evidence"),
                },
                "gate": {
                    "passed": (state.get("gate_result") or {}).get("passed"),
                    "failed_gates": (state.get("gate_result") or {}).get("failed_gates"),
                },
                "awaiting_review": True,
            }
            return {**mark_done(state, self.name), "lawyer_result": package}

        # 有终审决定 → 校验必填批注（SPEC 阶段四：必填批注）
        action = decision.get("action")
        comments = (decision.get("comments") or "").strip()
        reviewer = decision.get("reviewer_id")
        if action not in ("approved", "rejected"):
            raise ValueError(f"非法终审动作: {action}")
        if action == "rejected" and not comments:
            raise ValueError("驳回必须填写批注")
        if not reviewer:
            raise ValueError("终审必须记录终审人（执业律师）")

        result = {
            "awaiting_review": False,
            "action": action,
            "comments": comments,
            "reviewer_id": reviewer,
            "reviewed_at": utcnow().isoformat(),
            "done": True,
        }
        return {**mark_done(state, self.name), "lawyer_result": result, "lawyer_decision": decision}
