"""律师工作台 API（SPEC 阶段四：待办审批队列 / 案件详情聚合 / 终审操作 / 发起编排）"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.v1.deps import ensure_lawyer_approved, get_current_user, require_perms
from backend.app.core.utils import DomainError, gen_id
from backend.app.db.session import get_db
from backend.app.models import AgentRun, Case, User

router = APIRouter(tags=["工作台"])

AGENTS_OF_DETAIL = ["IntakeAgent", "FactAgent", "ResearchAgent", "RiskAgent", "DraftAgent",
                    "RedTeamAgent", "QAGateAgent", "LawyerDeskAgent"]


def _latest_agent_result(db: Session, case_id: str, agent_name: str) -> dict | None:
    row = db.execute(
        select(AgentRun.result_json).where(
            AgentRun.case_id == case_id,
            AgentRun.agent_name == agent_name,
            AgentRun.status == "success",
        ).order_by(AgentRun.started_at.desc()).limit(1)
    ).scalar()
    if not row:
        return None
    try:
        payload = json.loads(row)
    except (ValueError, TypeError):
        return None
    for key in ("intake_result", "fact_result", "research_result", "risk_result",
                "draft_result", "redteam_result", "gate_result", "lawyer_result",
                "delivery_result"):
        if key in payload:
            return payload[key]
    return payload


@router.get("/workbench/queue", summary="待办审批队列（律师终审 interrupt 暂停中的案件）")
def queue(user: User = Depends(require_perms("case:approve")), db: Session = Depends(get_db)):
    runs = db.execute(
        select(AgentRun).where(AgentRun.agent_name == "LawyerDeskAgent")
        .order_by(AgentRun.case_id, AgentRun.started_at.desc())
    ).scalars()
    latest_by_case: dict[str, tuple[AgentRun, dict]] = {}
    for r in runs:
        if r.case_id in latest_by_case:
            continue
        try:
            payload = json.loads(r.result_json or "{}")
        except (ValueError, TypeError):
            continue
        latest_by_case[r.case_id] = (r, payload)

    try:
        from backend.app.metrics import QUEUE_DEPTH

        QUEUE_DEPTH.set(len([1 for _, p in latest_by_case
                             if (p.get("lawyer_result") or {}).get("awaiting_review")]))
    except Exception:  # noqa: BLE001
        pass

    queue_items = []
    for case_id, (r, payload) in latest_by_case.items():
        lawyer = payload.get("lawyer_result") or {}
        delivered = db.execute(
            select(AgentRun.id).where(
                AgentRun.case_id == case_id,
                AgentRun.agent_name == "DeliveryAgent",
                AgentRun.status == "success",
            ).limit(1)
        ).scalar()
        if lawyer.get("awaiting_review") and not delivered:
            case = db.get(Case, case_id)
            queue_items.append({
                "case_id": case_id,
                "case_no": case.case_no if case else None,
                "title": case.title if case else None,
                "risk_level": case.risk_level if case else None,
                "awaiting_since": r.started_at.isoformat() if r.started_at else None,
            })
    return {"items": queue_items, "total": len(queue_items)}


@router.get("/workbench/cases/{case_id}", summary="案件详情聚合（事实/时间轴/风险/草稿/溯源/门禁报告）")
def case_detail(case_id: str, user: User = Depends(require_perms("case:read")),
                db: Session = Depends(get_db)):
    case = db.get(Case, case_id)
    if not case:
        # 兼容客户端按案件编号（ZJL-WB-xxx）查询
        case = db.execute(select(Case).where(Case.case_no == case_id)).scalar_one_or_none()
    if not case:
        raise DomainError("案件不存在", code="CASE_NOT_FOUND")
    detail = {
        "case_id": case.id,
        "case_no": case.case_no,
        "title": case.title,
        "status": case.status,
        "risk_level": case.risk_level,
        "force_manual": case.force_manual,
        "agents": {},
        "delivery": _latest_agent_result(db, case_id, "DeliveryAgent"),
    }
    for agent in AGENTS_OF_DETAIL:
        detail["agents"][agent] = _latest_agent_result(db, case_id, agent)
    return detail


class ApproveRequest(BaseModel):
    action: str = Field(..., description="approved / rejected")
    comments: str = Field("", description="批注（驳回必填）")
    reviewer_id: str = Field("", description="终审人（留空取当前用户）")


@router.post("/workbench/cases/{case_id}/approve", summary="律师终审（通过/驳回，恢复编排执行）")
def approve(case_id: str, body: ApproveRequest,
            user: User = Depends(require_perms("case:approve")),
            db: Session = Depends(get_db)):
    ensure_lawyer_approved(user)  # 待复核律师不能终审
    if body.action not in ("approved", "rejected"):
        raise DomainError("非法终审动作", code="INVALID_ACTION")
    if body.action == "rejected" and not body.comments.strip():
        raise DomainError("驳回必须填写批注", code="COMMENTS_REQUIRED")

    decision = {
        "action": body.action,
        "comments": body.comments.strip(),
        "reviewer_id": body.reviewer_id or user.id,
    }

    from langgraph.types import Command

    from orchestrator.graph import get_compiled_graph

    compiled = get_compiled_graph()
    config = {"configurable": {"thread_id": f"case-{case_id}"}}
    try:
        result = compiled.invoke(Command(resume=decision), config=config)
    except Exception as e:
        raise DomainError(f"编排恢复失败: {e}", code="RESUME_FAILED")

    delivery = result.get("delivery_result") or {}
    delivered = bool(delivery.get("delivery_id"))
    # CRM 回访自动化：交付成功后自动创建 3 日内回访任务（幂等）
    followup_id = None
    if delivered:
        try:
            from backend.app.crm.service import create_followup_for_case
            fup = create_followup_for_case(db, case_id, assigned_to=user.id)
            followup_id = fup.id
        except Exception:  # noqa: BLE001 回访失败不阻断交付主流程
            followup_id = None
    try:
        from backend.app.metrics import PIPELINE_OUTCOME

        PIPELINE_OUTCOME.labels("delivered" if delivered else "rejected").inc()
    except Exception:  # noqa: BLE001
        pass
    return {
        "case_id": case_id,
        "action": body.action,
        "delivered": delivered,
        "delivery_id": delivery.get("delivery_id"),
        "case_status": (result.get("caseops_result") or {}).get("case_status"),
        "agents_done": result.get("agents_done", []),
        "followup_id": followup_id,
    }


class StartRequest(BaseModel):
    description: str = Field(..., min_length=10, description="委托描述")
    doc_type: str = Field("indictment")


@router.post("/workbench/cases/start", summary="发起案件编排（真实 LLM 管道，至律师终审暂停）")
def start_case(body: StartRequest, user: User = Depends(require_perms("case:write")),
               db: Session = Depends(get_db)):
    ensure_lawyer_approved(user)  # 待复核律师不能接案
    case_id = gen_id("case_")
    trace_id = gen_id("trc_")

    # 工作台录入统一挂「工作台录入客户」（客户实名信息由后续 intake 核验补充）
    from backend.app.crypto.service import encrypt_field
    from backend.app.models import Client

    client = db.execute(
        select(Client).where(Client.name_encrypted == encrypt_field("工作台录入客户"))
    ).scalar_one_or_none()
    if not client:
        client = Client(name_encrypted=encrypt_field("工作台录入客户"), level="secret")
        db.add(client)
        db.flush()

    case = Case(
        id=case_id, client_id=client.id, case_no=f"ZJL-WB-{gen_id()[:8]}",
        title=body.description[:40], status="intake", risk_level="medium",
        force_manual=False, level="secret",
    )
    db.add(case)
    db.commit()

    from orchestrator.graph import CaseGraphState, get_compiled_graph

    state: CaseGraphState = {
        "case_id": case_id, "trace_id": trace_id,
        "client_input": {"description": body.description},
        "doc_type": body.doc_type, "agents_done": [], "redteam_rounds": 0,
    }
    compiled = get_compiled_graph()
    result = compiled.invoke(state, config={"configurable": {"thread_id": f"case-{case_id}"}})
    try:
        from backend.app.metrics import PIPELINE_DURATION, PIPELINE_OUTCOME

        import time as _t

        PIPELINE_OUTCOME.labels(
            "awaiting_lawyer" if "__interrupt__" in result
            else "degraded" if result.get("degraded_to_human") else "in_progress"
        ).inc()
    except Exception:  # noqa: BLE001
        pass
    return {
        "case_id": case_id,
        "degraded": result.get("degraded_to_human", False),
        "degrade_reason": result.get("degrade_reason"),
        "awaiting_lawyer": "__interrupt__" in result,
        "agents_done": result.get("agents_done", []),
    }
