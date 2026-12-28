"""数字员工受控执行服务（V3.0 D1）

- 只运行角色注册表声明的白名单节点，所有角色以 QAGate 输出门禁收尾
- 统一注入强制人工关键词、涉密文本/强制人工案件前置拦截与降级转人工
- 不调用 delivery/lawyer_desk/finance/case_ops 等终态节点
- 每次执行沿用 BaseAgent 幂等/超时/熔断/审计；角色提示词与模型元数据写入 AgentRun.model_meta
"""

from __future__ import annotations

import json
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.agents import get_agent
from backend.app.agents.base import AgentContext
from backend.app.core.utils import DomainError
from backend.app.crypto.service import classify_text, desensitize
from backend.app.digital_staff.registry import BANNED_WORKFLOW_NODES, DigitalStaffRole
from backend.app.models import AgentRun, Case

RESULT_KEYS = (
    "intake_result",
    "conflict_result",
    "triage_result",
    "fact_result",
    "ontology_result",
    "research_result",
    "risk_result",
    "gate_result",
)

_SECRET_ID_RE = re.compile(r"(?<!\d)(?:\d{15}|\d{17}[\dXx])(?!\d)")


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
        risk_names = (
            "、".join(f"{r.get('name', '风险')}（{r.get('severity', 'unknown')}）" for r in risks[:5]) or "未单列"
        )
        body = (
            f"[{role.display_name}] 内部辅助分析（须执业律师复核）：检索依据 {len(citations)} 条，"
            f"识别风险 {len(risks)} 项：{risk_names}。"
        )
        report = (research.get("report") or "").strip()
        if report:
            body += f"\n检索依据摘要：{report[:1200]}"
    return f"{body}\n{role.output_disclaimer}"


def run_role_workflow(
    role: DigitalStaffRole,
    *,
    case_id: str,
    message: str,
    trace_id: str,
    db: Session,
) -> dict:
    """按角色白名单执行现有 Agent 与 QAGate；前置拦截不调用任何 LLM。"""
    for node in role.workflow_nodes:
        if node in BANNED_WORKFLOW_NODES:
            raise DomainError(f"角色工作流包含禁止节点: {node}", code="DIGITAL_STAFF_NODE_FORBIDDEN")

    from backend.app.security.prompt_guard import detect_prompt_injection

    case = db.get(Case, case_id)
    escalation_reason: str | None = None

    # 安全前置：案件密级、强制人工标记、提示注入、涉密标识检测均先于任何 Agent/LLM 调用
    case_level = str(getattr(case.level, "value", case.level) or "secret").lower() if case is not None else "internal"
    if case_level == "secret":
        escalation_reason = "案件密级为 SECRET，公域模型不可用，已拒绝调用并转人工线下处理"
    elif case is not None and case.force_manual:
        escalation_reason = "案件已标记强制人工，已拒绝自动化分析并转律师处理"

    injection_hits = [] if escalation_reason else detect_prompt_injection(message)
    if injection_hits:
        escalation_reason = f"检测到疑似提示注入指令（{','.join(injection_hits[:3])}），已拦截并转人工"

    if not escalation_reason and (classify_text(message) == "secret" or _SECRET_ID_RE.search(message)):
        escalation_reason = "输入含身份证号/银行卡号等涉密字段，已拒绝发送公域模型并转人工脱敏处理"

    if not escalation_reason:
        keyword_hits = [kw for kw in role.escalation_keywords if kw and kw in message]
        if keyword_hits:
            escalation_reason = f"命中强制转人工关键词：{', '.join(keyword_hits[:5])}"

    # 进入 Agent 前先做确定性脱敏；原始消息仅加密落库于会话表
    safe_message = desensitize(message) or ""
    state: dict = {
        "case_id": case_id,
        "trace_id": trace_id,
        "client_input": {"description": safe_message},
        "force_manual": bool(case.force_manual) if case else False,
    }
    model_meta: dict[str, dict | None] = {}

    def agent_ctx() -> AgentContext:
        return AgentContext(
            case_id=case_id,
            trace_id=trace_id,
            db=db,
            extras={
                "role_prompt": role.prompt_text,
                "role_prompt_id": role.prompt_id,
                "role_prompt_version": role.prompt_version,
            },
        )

    if not escalation_reason:
        for node in role.workflow_nodes:
            if node == "qa_gate":
                continue
            agent = get_agent(node)
            ctx = agent_ctx()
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

    # 非升级候选输出统一经 QAGate（内部辅助档案）；门禁不通过则不返回候选正文
    if not escalation_reason:
        try:
            gate_state = {
                **state,
                "candidate_text": _build_reply(role, {k: state[k] for k in RESULT_KEYS if state.get(k)}, False, None),
                "gate_profile": "digital_staff_internal",
                "role_requires_research": "research" in role.workflow_nodes,
            }
            gate_updates = get_agent("qa_gate").execute(gate_state, agent_ctx()) or {}
            state.update(gate_updates)
            gate_meta = _latest_model_meta(db, case_id, "QAGateAgent")
            if gate_meta is not None:
                model_meta["qa_gate"] = gate_meta
            gate_result = state.get("gate_result") or {}
            if not gate_result.get("passed"):
                failed = ",".join(gate_result.get("failed_gates") or [])
                escalation_reason = f"质量门禁未通过（{failed or '未知项'}），已转人工复核"
        except Exception as e:  # noqa: BLE001 门禁异常必须失败安全
            escalation_reason = f"质量门禁执行异常（{type(e).__name__}），已转人工复核"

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
