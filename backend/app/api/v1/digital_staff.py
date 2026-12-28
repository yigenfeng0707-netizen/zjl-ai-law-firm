"""AI 律师助理（数字员工）受控接口（V3.0 D1）

- GET  /digital-staff                                        角色列表（受权限控制）
- POST /digital-staff/{role_code}/sessions                  创建会话（绑定案件）
- GET  /digital-staff/{role_code}/sessions/{session_id}     会话与消息记录
- POST /digital-staff/{role_code}/chat                      受控对话/任务（白名单 Agent）
- POST /digital-staff/{role_code}/sessions/{session_id}/handoff  人工接管

安全：仅持有 digital_staff:use 的内部角色可用；案件行级权限校验；所有调用写审计；
本模块不提供终审、交付、签章、支付、知识发布等终态操作入口。
"""

from __future__ import annotations

import hashlib
import json

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.v1.deps import require_perms
from backend.app.audit.service import write_audit
from backend.app.core.config import get_settings
from backend.app.core.utils import DomainError, PermissionDeniedError, gen_id
from backend.app.db.session import get_db
from backend.app.digital_staff.registry import ROLES, DigitalStaffRole
from backend.app.digital_staff.service import run_role_workflow
from backend.app.models import Case, DigitalStaffMessage, DigitalStaffSession, User
from backend.app.rbac.service import can_access_case

router = APIRouter(prefix="/digital-staff", tags=["AI律师助理"])


def _get_role_or_raise(role_code: str) -> DigitalStaffRole:
    if not get_settings().digital_staff_enabled:
        raise DomainError("数字员工功能已停用", code="DIGITAL_STAFF_DISABLED")
    role = ROLES.get(role_code)
    if not role or not role.enabled:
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


class SessionCreate(BaseModel):
    case_id: str = Field(min_length=1, max_length=64)


class ChatRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=2, max_length=8000)


class HandoffRequest(BaseModel):
    reason: str | None = Field(None, max_length=255)


@router.get("", summary="列出可用的 AI 律师助理角色（内部）")
def list_digital_staff(user: User = Depends(require_perms("digital_staff:use"))):
    settings = get_settings()
    roles = [r.public_dict() for r in ROLES.values() if r.enabled]
    return {"enabled": bool(settings.digital_staff_enabled), "roles": roles}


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
    return {
        "session_id": session.id,
        "role_code": session.role_code,
        "case_id": session.case_id,
        "status": session.status,
        "handoff_reason": session.handoff_reason,
        "messages": [
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "result": json.loads(m.result_json) if m.result_json else None,
                "citations": json.loads(m.citations_json) if m.citations_json else [],
                "model_meta": json.loads(m.model_meta_json) if m.model_meta_json else None,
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
    if session.status != "active":
        raise DomainError("会话已转人工或关闭，请创建新会话或由律师处理", code="DIGITAL_STAFF_SESSION_INACTIVE")

    db.add(
        DigitalStaffMessage(
            id=gen_id("dsm_"),
            session_id=session.id,
            role="user",
            content=body.message,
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
    if escalated:
        session.status = "handed_off"
        session.handoff_reason = (outcome.get("escalation_reason") or "强制转人工")[:255]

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
    }
    db.add(
        DigitalStaffMessage(
            id=gen_id("dsm_"),
            session_id=session.id,
            role="assistant",
            content=outcome["reply"],
            result_json=json.dumps(response_payload, ensure_ascii=False, default=str),
            citations_json=json.dumps(outcome["citations"], ensure_ascii=False, default=str),
            model_meta_json=json.dumps(outcome["model_meta"], ensure_ascii=False, default=str),
            escalated=escalated,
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
            detail={"role_code": role.role_code, "reason": session.handoff_reason},
        )
    db.commit()
    return response_payload


@router.post("/{role_code}/sessions/{session_id}/handoff", summary="人工接管数字员工会话")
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
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="DIGITAL_STAFF_HANDOFF",
        resource_type="digital_staff_session",
        resource_id=session.id,
        detail={"role_code": role.role_code, "reason": reason, "manual": True},
    )
    db.commit()
    return {"session_id": session.id, "status": session.status, "handoff_reason": session.handoff_reason}
