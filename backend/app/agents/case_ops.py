"""CaseOpsAgent —— 案件全流程运营（SPEC 1.3.2）

职责：
- 案件状态机推进（对齐 CaseStatus 流转：intake→conflict→triage→…→delivered/archived）
- 进度同步：生成客户可见进度摘要（脱敏）
- 待办工单生成（补件/审批/回访）

确定性状态机逻辑，不依赖 LLM。
"""

from __future__ import annotations

from backend.app.agents.base import AgentContext, BaseAgent
from backend.app.agents.state import mark_done
from backend.app.core.utils import utcnow
from backend.app.models import Case

# 案件状态机（对齐 models.CaseStatus；强制人工案件直接进入 blocked 待人工）
NEXT_STATUS = {
    "intake": "conflict",
    "conflict": "triage",
    "triage": "analyzing",
    "analyzing": "drafting",
    "drafting": "review",
    "review": "lawyer_review",
    "lawyer_review": "delivered",
}


class CaseOpsAgent(BaseAgent):
    name = "CaseOpsAgent"
    description = "案件全流程运营"
    complexity = "low"
    sensitivity = "internal"
    timeout_seconds = 60
    max_retries = 0

    def input_keys(self) -> list[str]:
        return ["case_id", "delivery_result", "gate_result", "force_manual", "degraded_to_human"]

    def run(self, state: dict, ctx: AgentContext) -> dict:
        case = ctx.db.get(Case, state["case_id"])
        if not case:
            raise ValueError(f"案件不存在: {state['case_id']}")

        delivered = bool((state.get("delivery_result") or {}).get("delivery_id"))
        force_manual = state.get("force_manual", False)
        degraded = state.get("degraded_to_human", False)

        if delivered:
            new_status = "delivered"
        elif force_manual or degraded:
            new_status = "blocked"  # 人工待办
        else:
            new_status = NEXT_STATUS.get(case.status, case.status)

        if new_status != case.status:
            case.status = new_status
            ctx.db.commit()

        # 客户可见进度（脱敏摘要）
        progress = {
            "intake": "需求受理",
            "conflict": "利益冲突核查",
            "triage": "案件分级",
            "analyzing": "分析中",
            "drafting": "文书起草",
            "review": "质量门禁",
            "lawyer_review": "律师终审",
            "delivered": "已交付",
            "blocked": "人工处理中",
            "archived": "已归档",
        }
        todos = []
        if force_manual or degraded:
            todos.append("分配执业律师人工处理")
        if (state.get("intake_result") or {}).get("missing_info"):
            todos.append("向客户补件：缺失信息待补充")
        if new_status == "lawyer_review":
            todos.append("律师终审待办")

        result = {
            "case_status": new_status,
            "previous_status": case.status,
            "client_progress": progress.get(new_status, new_status),
            "todos": todos,
            "synced_at": utcnow().isoformat(),
            "done": True,
        }
        return {**mark_done(state, self.name), "caseops_result": result}
