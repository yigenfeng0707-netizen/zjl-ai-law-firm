"""数字员工受控执行服务（V3.0 D1）

- 只运行角色注册表声明的工作流节点（白名单顺序执行）
- 统一注入强制人工关键词、降级/冲突/高风险/引用违规触发转人工
- 不调用 delivery/lawyer_desk/finance/case_ops 等终态节点
- 每次执行沿用 BaseAgent 幂等/超时/熔断/审计；元数据写入 AgentRun.model_meta
"""

from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.agents import get_agent
from backend.app.agents.base import AgentContext
from backend.app.core.utils import DomainError
from backend.app.digital_staff.registry import BANNED_WORKFLOW_NODES, DigitalStaffRole
from backend.app.models import AgentRun

RESULT_KEYS = (
    "intake_result",
    "conflict_result",
    "triage_result",
    "fact_result",
    "ontology_result",
    "research_result",
    "risk_result",
)


def _latest_model_meta(db: Session, case_id: str, agent_name: str) -> dict | None:
    row = (
        db.execute(
            select(AgentRun)
            .where(AgentRun.case_id == case_id, AgentRun.agent_name == agent_name)
            .order_by(AgentRun.started_at.desc(), AgentRun.id.desc())
            .limit(1)
        )
        .scalars()
        .first()
    )
    if not row or not row.model_meta:
        return None
    try:
        return json.loads(row.model_meta)
    except (TypeError, ValueError):
        return None


def _build_reply(role: DigitalStaffRole, results: dict, escalated: bool, reason: str | None) -> str:
    if escalated:
        body = f"[{role.display_name}] 已转人工处理：{reason or '触发强制人工规则'}"
    elif role.role_code == "intake_assistant":
        intake = results.get("intake_result") or {}
        triage = results.get("triage_result") or {}
        missing = "、".join(intake.get("missing_info") or []) or "无"
        body = (
            f"[{role.display_name}] 需求摘要：{(intake.get('summary') or '')[:200]}；"
            f"初判案由：{intake.get('case_type') or '待补充'}；"
            f"风险等级：{triage.get('risk_level') or '未知'}；待补信息：{missing}"
        )
    else:
        research = results.get("research_result") or {}
        risk = results.get("risk_result") or {}
        citations = research.get("citations") or []
        risks = risk.get("risks") or []
        body = (
            f"[{role.display_name}] 已完成内部辅助分析：检索依据 {len(citations)} 条，"
            f"识别风险 {len(risks)} 项，最高等级 {risk.get('top_severity') or 'unknown'}。"
            "结果仅供内部参考，须执业律师复核。"
        )
    return f"{body}\n{role.output_disclaimer}"


def run_role_workflow(
    role: DigitalStaffRole,
    *,
    case_id: str,
    message: str,
    trace_id: str,
    db: Session,
) -> dict:
    """按角色白名单顺序执行现有 Agent，并返回结构化结果与转人工判定。"""
    for node in role.workflow_nodes:
        if node in BANNED_WORKFLOW_NODES:
            raise DomainError(f"角色工作流包含禁止节点: {node}", code="DIGITAL_STAFF_NODE_FORBIDDEN")

    # 安全前置：提示注入检测（先于一切 Agent 调用；宁拦不错）
    from backend.app.security.prompt_guard import detect_prompt_injection

    escalation_reason: str | None = None
    injection_hits = detect_prompt_injection(message)
    if injection_hits:
        escalation_reason = f"检测到疑似提示注入指令（{','.join(injection_hits[:3])}），已拦截并转人工"

    if not escalation_reason:
        keyword_hits = [kw for kw in role.escalation_keywords if kw and kw in message]
        if keyword_hits:
            escalation_reason = f"命中强制转人工关键词：{', '.join(keyword_hits[:5])}"

    state: dict = {
        "case_id": case_id,
        "trace_id": trace_id,
        "client_input": {"description": message},
    }
    model_meta: dict[str, dict | None] = {}

    if not escalation_reason:
        for node in role.workflow_nodes:
            agent = get_agent(node)
            ctx = AgentContext(case_id=case_id, trace_id=trace_id, db=db)
            try:
                updates = agent.execute(state, ctx) or {}
            except DomainError as e:
                escalation_reason = f"{agent.name} 执行降级：{e.code}"
                break
            except Exception as e:  # noqa: BLE001 失败安全：任何异常转人工，不输出结论
                escalation_reason = f"{agent.name} 执行异常：{type(e).__name__}"
                break
            state.update(updates)
            meta = _latest_model_meta(db, case_id, agent.name)
            if meta is not None:
                model_meta[node] = meta

            if state.get("degraded_to_human"):
                escalation_reason = (state.get("degrade_reason") or "编排降级人工")[:200]
                break
            conflict = state.get("conflict_result") or {}
            if conflict.get("conflict_hit"):
                escalation_reason = "利益冲突检索命中，转人工核查"
                break
            triage = state.get("triage_result") or {}
            if triage.get("force_manual"):
                hits = "、".join((triage.get("force_manual_hits") or [])[:5])
                escalation_reason = f"强制人工业务：{hits or '清单命中'}"
                break

    if not escalation_reason:
        for key in (
            "intake_result",
            "fact_result",
            "ontology_result",
            "research_result",
            "risk_result",
            "triage_result",
        ):
            item = state.get(key) or {}
            if item.get("llm_degraded"):
                escalation_reason = "模型降级，已转人工处理"
                break
    if not escalation_reason:
        research = state.get("research_result") or {}
        if research.get("empty"):
            escalation_reason = "法规检索无结果，转人工检索"
        elif research.get("citation_violations"):
            escalation_reason = "检测到引用违规/失效法条，转人工复核"
    if not escalation_reason:
        risk = state.get("risk_result") or {}
        if risk.get("top_severity") in ("high", "critical"):
            escalation_reason = f"风险等级 {risk.get('top_severity')}，强制转人工复核"

    results = {k: state[k] for k in RESULT_KEYS if state.get(k)}
    reply = _build_reply(role, results, bool(escalation_reason), escalation_reason)
    return {
        "reply": reply,
        "results": results,
        "citations": (state.get("research_result") or {}).get("citations") or [],
        "escalated": bool(escalation_reason),
        "escalation_reason": escalation_reason,
        "model_meta": model_meta,
        "prompt_id": role.prompt_id,
        "prompt_version": role.prompt_version,
        "disclaimer": role.output_disclaimer,
    }
