"""共享图状态定义（对齐 16 Agent 流转，阶段二完整版）"""

from __future__ import annotations

from typing_extensions import TypedDict


class CaseGraphState(TypedDict, total=False):
    """案件编排状态（SPEC 1.3.1 业务编排层）"""

    # ---- 基础标识 ----
    case_id: str
    trace_id: str
    client_id: str
    current_agent: str
    agents_done: list[str]

    # ---- 输入 ----
    client_input: dict          # 客户委托输入（需求描述、材料清单）
    intake_result: dict | None
    conflict_result: dict | None
    triage_result: dict | None
    fact_result: dict | None
    ontology_result: dict | None
    research_result: dict | None
    risk_result: dict | None
    draft_result: dict | None
    redteam_result: dict | None
    gate_result: dict | None
    lawyer_result: dict | None
    delivery_result: dict | None
    caseops_result: dict | None
    finance_result: dict | None
    learning_result: dict | None
    governance_result: dict | None

    # ---- 流程控制 ----
    force_manual: bool          # 强制人工业务（SPEC 1.2.2：零自动化交付）
    degraded_to_human: bool     # 熔断/异常降级人工
    degrade_reason: str | None
    gate_passed: bool
    redteam_rounds: int         # 对抗轮次（防死循环，上限 2）
    lawyer_decision: dict | None  # 律师终审决定（approved/rejected + 批注）
    errors: list[str]


def mark_done(state: dict, agent_name: str) -> dict:
    """标准状态增量：标记 Agent 已完成"""
    return {"current_agent": agent_name, "agents_done": [*state.get("agents_done", []), agent_name]}
