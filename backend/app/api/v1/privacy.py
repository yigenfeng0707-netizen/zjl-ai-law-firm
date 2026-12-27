"""个人信息保护端点（SPEC SEC-07 / T-27）

- GET  /privacy/export          个人信息副本导出（查阅/复制权）
- POST /privacy/delete-request  账号注销与个人信息匿名化（删除权；法律留存义务范围内案件记录保留）
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.v1.deps import get_current_user
from backend.app.audit.service import write_audit
from backend.app.core.utils import AuthError, DomainError
from backend.app.db.session import get_db
from backend.app.models import AuditLog, Case, CaseMember, User, UserRole
from backend.app.security.jwt_service import load_user_roles, revoke_session, revoke_token
from backend.app.security.login_service import verify_password

router = APIRouter(prefix="/privacy", tags=["个人信息保护"])


@router.get("/export", summary="导出我的个人信息副本（查阅/复制权）")
def export_my_data(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    roles = load_user_roles(db, user.id)
    case_rows = (
        db.execute(select(Case).join(CaseMember, CaseMember.case_id == Case.id).where(CaseMember.user_id == user.id))
        .scalars()
        .all()
    )
    audit_count = db.query(AuditLog).filter(AuditLog.actor_id == user.id).count()
    recent_audits = (
        db.execute(select(AuditLog).where(AuditLog.actor_id == user.id).order_by(AuditLog.created_at.desc()).limit(100))
        .scalars()
        .all()
    )
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="PRIVACY_DATA_EXPORT",
        resource_type="user",
        resource_id=user.id,
    )
    db.commit()
    return {
        "exported_at": datetime.now(UTC).isoformat(),
        "personal_data": {
            "id": user.id,
            "username": user.username,
            "email": user.email,
            "roles": roles,
            "is_active": user.is_active,
            "review_status": user.review_status,
            "created_at": user.created_at.isoformat() if user.created_at else None,
            "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
        },
        "related_cases": [
            {"id": c.id, "case_no": c.case_no, "title": c.title, "status": str(c.status)} for c in case_rows
        ],
        "activity_summary": {
            "audit_records": audit_count,
            "recent_actions": [
                {"action": a.action, "at": a.created_at.isoformat() if a.created_at else None, "result": a.result}
                for a in recent_audits
            ],
        },
        "note": "依据《个人信息保护法》，您有权查阅、复制您的个人信息；案件档案及审计记录按法律法规留存期限保存。",
    }


class DeleteRequest(BaseModel):
    password: str
    confirm: bool = False


@router.post("/delete-request", summary="账号注销与个人信息匿名化（删除权）")
def delete_account(
    body: DeleteRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not body.confirm:
        raise DomainError("请确认注销（confirm=true）", code="CONFIRM_REQUIRED")
    if not verify_password(body.password, user.password_hash):
        raise AuthError("密码错误，无法注销")
    user_id = user.id
    # 匿名化个人标识；案件/审计等法定留存记录保留但去标识化
    user.username = f"deleted_{user_id[-8:]}"
    user.email = f"deleted_{user_id[-8:]}@anonymized.local"
    user.real_name_encrypted = None
    user.license_no_encrypted = None
    user.is_active = False
    db.query(UserRole).filter(UserRole.user_id == user_id).delete()
    principal = getattr(request.state, "principal", None)
    if principal is not None:
        revoke_token(principal.token_id)
        revoke_session(getattr(principal, "sid", None))
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user_id,
        action="PRIVACY_DELETE_REQUEST",
        resource_type="user",
        resource_id=user_id,
        detail={"anonymized": True},
    )
    db.commit()
    return {
        "status": "deleted",
        "message": "账号已注销并匿名化个人信息；案件档案与审计记录依法定留存期限保存。",
    }
