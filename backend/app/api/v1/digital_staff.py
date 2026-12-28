"""AI 律师助理（数字员工）受控接口（V3.0 D1-D3）

安全：仅持有 digital_staff:use 的内部角色可用；案件行级权限校验；消息正文加密存储；
转人工生成独立待办（由具终审权且被指派该案的执业律师处理），不伪造 LangGraph 终审中断。
本模块不提供终审交付、签章、支付、知识发布等终态操作入口。
"""

from __future__ import annotations

import hashlib
import json

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.v1.deps import ensure_lawyer_approved, require_perms
from backend.app.audit.service import write_audit
from backend.app.core.config import get_settings
from backend.app.core.utils import DomainError, PermissionDeniedError, gen_id, utcnow
from backend.app.crypto.service import decrypt_field, encrypt_field
from backend.app.db.session import get_db
from backend.app.digital_staff.registry import ROLES, DigitalStaffRole
from backend.app.digital_staff.service import run_role_workflow
from backend.app.models import (
    Case,
    DigitalStaffHandoff,
    DigitalStaffMessage,
    DigitalStaffSession,
    User,
)
from backend.app.rbac.service import can_access_case, can_approve_case

router = APIRouter(prefix="/digital-staff", tags=["AI律师助理"])

_ENC_PREFIX = "enc:v1:"
_ROLE_FLAG_ATTR = {
    "intake_assistant": "digital_staff_intake_enabled",
    "contract_review_assistant": "digital_staff_contract_review_enabled",
    "labor_assistant": "digital_staff_labor_enabled",
}


def _seal(text: str | None) -> str | None:
    if text is None:
        return None
    return _ENC_PREFIX + (encrypt_field(text) or "")


def _unseal(value: str | None) -> str | None:
    if value is None:
        return None
    if value.startswith(_ENC_PREFIX):
        return decrypt_field(value[len(_ENC_PREFIX) :])
    return value  # 兼容迁移前未加密的历史测试/试点消息


def _pack_json(payload: dict | list) -> str:
    return _seal(json.dumps(payload, ensure_ascii=False, default=str)) or ""


def _unpack_json(value: str | None):
    raw = _unseal(value)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _load_plain_json(value: str | None) -> dict | None:
    if not value:
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def _role_enabled(settings, role_code: str) -> bool:
    attr = _ROLE_FLAG_ATTR.get(role_code)
    return bool(settings.digital_staff_enabled and attr and getattr(settings, attr, False))


def _get_role_or_raise(role_code: str) -> DigitalStaffRole:
    settings = get_settings()
    if not settings.digital_staff_enabled:
        raise DomainError("数字员工功能已停用", code="DIGITAL_STAFF_DISABLED")
    role = ROLES.get(role_code)
    if not role or not _role_enabled(settings, role_code):
        raise DomainError("数字员工角色不存在或未启用", code="DIGITAL_STAFF_ROLE_UNAVAILABLE")
    return role


def _get_session_or_raise(db: Session, user: User, role_code: str, session_id: str) -> DigitalStaffSession:
    session = db.get(DigitalStaffSession, session_id)
    if not session or session.role_code != role_code:
        raise DomainError("会话不存在", code="DIGITAL_STAFF_SESSION_NOT_FOUND")
    if session.created_by != user.id:
        raise PermissionDeniedError("无权访问他人数字员工会话")
    if not can_access_case(db, user, session.case_id, write=False):
        raise PermissionDeniedError("无权访问该案件")
    return session


def _ensure_handoff(
    db: Session,
    session: DigitalStaffSession,
    *,
    reason: str,
    trace_id: str,
) -> DigitalStaffHandoff:
    existing = db.execute(
        select(DigitalStaffHandoff).where(DigitalStaffHandoff.session_id == session.id)
    ).scalar_one_or_none()
    if existing:
        return existing
    task = DigitalStaffHandoff(
        id=gen_id("dsh_"),
        session_id=session.id,
        role_code=session.role_code,
        case_id=session.case_id,
        reason=_seal(reason[:255]) or "",
        status="open",
        created_by=session.created_by,
    )
    db.add(task)
    db.flush()
    write_audit(
        db,
        trace_id=trace_id,
        actor_id=session.created_by,
        action="DIGITAL_STAFF_HANDOFF_TASK_CREATED",
        resource_type="digital_staff_handoff",
        resource_id=task.id,
        detail={"session_id": session.id, "role_code": session.role_code, "case_id": session.case_id},
    )
    return task


def _handoff_to_dict(task: DigitalStaffHandoff, session_status: str | None = None) -> dict:
    return {
        "handoff_id": task.id,
        "session_id": task.session_id,
        "role_code": task.role_code,
        "case_id": task.case_id,
        "reason": _unseal(task.reason) or "",
        "status": task.status,
        "created_by": task.created_by,
        "resolved_by": task.resolved_by,
        "resolution_note": _unseal(task.resolution_note),
        "resolved_at": task.resolved_at.isoformat() if task.resolved_at else None,
        "created_at": task.created_at.isoformat() if task.created_at else None,
        "session_status": session_status,
    }


def open_handoffs_for_queue(db: Session, user: User) -> list[dict]:
    """供律师工作台待办队列合并展示；只列出当前律师具该案终审权的待办。"""
    tasks = (
        db.execute(
            select(DigitalStaffHandoff)
            .where(DigitalStaffHandoff.status == "open")
            .order_by(DigitalStaffHandoff.created_at.asc())
        )
        .scalars()
        .all()
    )
    items: list[dict] = []
    for task in tasks:
        if not can_approve_case(db, user, task.case_id):
            continue
        case = db.get(Case, task.case_id)
        items.append(
            {
                "kind": "digital_staff_handoff",
                "queue_key": f"ds_{task.id}",
                "handoff_id": task.id,
                "session_id": task.session_id,
                "role_code": task.role_code,
                "handoff_reason": _unseal(task.reason) or "",
                "case_id": task.case_id,
                "case_no": case.case_no if case else None,
                "title": case.title if case else None,
                "risk_level": (case.risk_level.value if case and case.risk_level else "low"),
                "awaiting_since": task.created_at.isoformat() if task.created_at else None,
            }
        )
    return items


class SessionCreate(BaseModel):
    case_id: str = Field(min_length=1, max_length=64)


class ChatRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=2, max_length=8000)
    request_id: str | None = Field(None, min_length=8, max_length=64)


class HandoffRequest(BaseModel):
    reason: str | None = Field(None, max_length=255)


class ResolveHandoffRequest(BaseModel):
    note: str = Field(min_length=2, max_length=2000)


@router.get("", summary="列出可用的 AI 律师助理角色（内部）")
def list_digital_staff(user: User = Depends(require_perms("digital_staff:use"))):
    settings = get_settings()
    roles = [r.public_dict() for r in ROLES.values() if _role_enabled(settings, r.role_code)]
    return {"enabled": bool(settings.digital_staff_enabled), "roles": roles}


@router.get("/handoffs", summary="查看分派给我的数字员工转人工待办")
def list_handoffs(
    status: str = "open",
    user: User = Depends(require_perms("case:approve")),
    db: Session = Depends(get_db),
):
    stmt = select(DigitalStaffHandoff).order_by(DigitalStaffHandoff.created_at.desc())
    if status != "all":
        stmt = stmt.where(DigitalStaffHandoff.status == status)
    tasks = db.execute(stmt).scalars().all()
    visible = []
    for task in tasks:
        if can_approve_case(db, user, task.case_id):
            session = db.get(DigitalStaffSession, task.session_id)
            visible.append(_handoff_to_dict(task, session.status if session else None))
    return {"items": visible, "total": len(visible)}


@router.post("/handoffs/{handoff_id}/resolve", summary="执业律师完成数字员工人工接管待办")
def resolve_handoff(
    handoff_id: str,
    body: ResolveHandoffRequest,
    request: Request,
    user: User = Depends(require_perms("case:approve")),
    db: Session = Depends(get_db),
):
    ensure_lawyer_approved(user)
    task = db.get(DigitalStaffHandoff, handoff_id)
    if not task:
        raise DomainError("接管待办不存在", code="DIGITAL_STAFF_HANDOFF_NOT_FOUND")
    session = db.get(DigitalStaffSession, task.session_id)
    if task.status != "resolved":
        if not can_approve_case(db, user, task.case_id):
            raise PermissionDeniedError("仅该案具终审权的执业律师可处理该接管待办")
        task.status = "resolved"
        task.resolved_by = user.id
        task.resolution_note = _seal(body.note.strip())
        task.resolved_at = utcnow()
        if session:
            session.status = "closed"
        write_audit(
            db,
            trace_id=request.state.trace_id,
            actor_id=user.id,
            action="DIGITAL_STAFF_HANDOFF_RESOLVED",
            resource_type="digital_staff_handoff",
            resource_id=task.id,
            detail={
                "session_id": task.session_id,
                "case_id": task.case_id,
                "note_sha256": hashlib.sha256(body.note.encode()).hexdigest()[:32],
            },
        )
        db.commit()
    return _handoff_to_dict(task, session.status if session else None)


@router.post("/{role_code}/sessions", summary="创建数字员工会话（绑定案件）")
def create_session(
    role_code: str,
    body: SessionCreate,
    request: Request,
    user: User = Depends(require_perms("digital_staff:use")),
    db: Session = Depends(get_db),
):
    role = _get_role_or_raise(role_code)
    case = db.get(Case, body.case_id)
    if not case:
        raise DomainError("案件不存在", code="CASE_NOT_FOUND")
    if not can_access_case(db, user, case.id, write=False):
        raise PermissionDeniedError("无权访问该案件")
    session = DigitalStaffSession(
        id=gen_id("dss_"),
        role_code=role.role_code,
        case_id=case.id,
        created_by=user.id,
        status="active",
        trace_id=request.state.trace_id,
    )
    db.add(session)
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="DIGITAL_STAFF_SESSION_CREATED",
        resource_type="digital_staff_session",
        resource_id=session.id,
        detail={"role_code": role.role_code, "case_id": case.id, "prompt_id": role.prompt_id},
    )
    db.commit()
    return {
        "session_id": session.id,
        "role_code": role.role_code,
        "case_id": session.case_id,
        "status": session.status,
        "created_at": session.created_at.isoformat() if session.created_at else None,
    }


@router.get("/{role_code}/sessions/{session_id}", summary="查看数字员工会话与消息")
def get_session(
    role_code: str,
    session_id: str,
    user: User = Depends(require_perms("digital_staff:use")),
    db: Session = Depends(get_db),
):
    _get_role_or_raise(role_code)
    session = _get_session_or_raise(db, user, role_code, session_id)
    msgs = (
        db.execute(
            select(DigitalStaffMessage)
            .where(DigitalStaffMessage.session_id == session.id)
            .order_by(DigitalStaffMessage.created_at.asc())
        )
        .scalars()
        .all()
    )
    task = db.execute(
        select(DigitalStaffHandoff).where(DigitalStaffHandoff.session_id == session.id)
    ).scalar_one_or_none()
    return {
        "session_id": session.id,
        "role_code": session.role_code,
        "case_id": session.case_id,
        "status": session.status,
        "handoff_reason": session.handoff_reason,
        "handoff_id": task.id if task else None,
        "handoff_status": task.status if task else None,
        "messages": [
            {
                "id": m.id,
                "role": m.role,
                "content": _unseal(m.content),
                "result": _unpack_json(m.result_json),
                "citations": _unpack_json(m.citations_json) or [],
                "model_meta": _load_plain_json(m.model_meta_json),
                "escalated": m.escalated,
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m in msgs
        ],
    }


@router.post("/{role_code}/chat", summary="数字员工受控对话/任务（白名单 Agent + 强制转人工）")
def chat(
    role_code: str,
    body: ChatRequest,
    request: Request,
    user: User = Depends(require_perms("digital_staff:use")),
    db: Session = Depends(get_db),
):
    role = _get_role_or_raise(role_code)
    session = _get_session_or_raise(db, user, role_code, body.session_id)

    if body.request_id:
        prior = db.execute(
            select(DigitalStaffMessage)
            .where(
                DigitalStaffMessage.session_id == session.id,
                DigitalStaffMessage.role == "assistant",
                DigitalStaffMessage.request_id == body.request_id,
            )
            .limit(1)
        ).scalar_one_or_none()
        if prior and prior.result_json:
            cached = _unpack_json(prior.result_json)
            if isinstance(cached, dict):
                return cached

    if session.status != "active":
        raise DomainError("会话已转人工或关闭，请创建新会话或由律师处理", code="DIGITAL_STAFF_SESSION_INACTIVE")

    db.add(
        DigitalStaffMessage(
            id=gen_id("dsm_"),
            session_id=session.id,
            role="user",
            content=_seal(body.message),
        )
    )
    db.flush()

    outcome = run_role_workflow(
        role,
        case_id=session.case_id,
        message=body.message,
        trace_id=request.state.trace_id,
        db=db,
    )
    escalated = bool(outcome["escalated"])
    handoff_id = None
    if escalated:
        session.status = "handed_off"
        session.handoff_reason = (outcome.get("escalation_reason") or "强制转人工")[:255]
        handoff_id = _ensure_handoff(
            db,
            session,
            reason=session.handoff_reason,
            trace_id=request.state.trace_id,
        ).id

    response_payload = {
        "session_id": session.id,
        "role_code": role.role_code,
        "reply": outcome["reply"],
        "results": outcome["results"],
        "citations": outcome["citations"],
        "escalated": escalated,
        "escalation_reason": outcome["escalation_reason"],
        "prompt_id": outcome["prompt_id"],
        "prompt_version": outcome["prompt_version"],
        "disclaimer": outcome["disclaimer"],
        "session_status": session.status,
        "handoff_id": handoff_id,
    }
    db.add(
        DigitalStaffMessage(
            id=gen_id("dsm_"),
            session_id=session.id,
            role="assistant",
            content=_seal(outcome["reply"]),
            result_json=_pack_json(response_payload),
            citations_json=_pack_json(outcome["citations"]),
            model_meta_json=json.dumps(outcome["model_meta"], ensure_ascii=False, default=str),
            escalated=escalated,
            request_id=body.request_id,
        )
    )
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="DIGITAL_STAFF_CHAT",
        resource_type="digital_staff_session",
        resource_id=session.id,
        detail={
            "role_code": role.role_code,
            "case_id": session.case_id,
            "prompt_id": role.prompt_id,
            "prompt_version": role.prompt_version,
            "input_sha256": hashlib.sha256(body.message.encode("utf-8")).hexdigest()[:32],
            "escalated": escalated,
        },
    )
    if escalated:
        write_audit(
            db,
            trace_id=request.state.trace_id,
            actor_id=user.id,
            action="DIGITAL_STAFF_HANDOFF",
            resource_type="digital_staff_session",
            resource_id=session.id,
            detail={"role_code": role.role_code, "reason": session.handoff_reason, "handoff_id": handoff_id},
        )
    db.commit()
    return response_payload


@router.post("/{role_code}/sessions/{session_id}/handoff", summary="人工接管数字员工会话并生成律师待办")
def handoff(
    role_code: str,
    session_id: str,
    request: Request,
    body: HandoffRequest | None = None,
    user: User = Depends(require_perms("digital_staff:use")),
    db: Session = Depends(get_db),
):
    role = _get_role_or_raise(role_code)
    session = _get_session_or_raise(db, user, role_code, session_id)
    reason = ((body.reason if body else None) or "律师主动接管")[:255]
    session.status = "handed_off"
    session.handoff_reason = reason
    task = _ensure_handoff(db, session, reason=reason, trace_id=request.state.trace_id)
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="DIGITAL_STAFF_HANDOFF",
        resource_type="digital_staff_session",
        resource_id=session.id,
        detail={"role_code": role.role_code, "reason": reason, "manual": True, "handoff_id": task.id},
    )
    db.commit()
    return {
        "session_id": session.id,
        "status": session.status,
        "handoff_reason": session.handoff_reason,
        "handoff_id": task.id,
    }
