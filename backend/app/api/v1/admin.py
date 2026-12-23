"""平台管理端点：律师注册复核（主任/管理员）"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.v1.deps import get_current_user
from backend.app.audit.service import write_audit
from backend.app.core.utils import DomainError, PermissionDeniedError
from backend.app.crypto.service import decrypt_field, mask_name
from backend.app.db.session import get_db
from backend.app.models import User
from backend.app.security.jwt_service import load_user_roles

router = APIRouter(prefix="/admin", tags=["平台管理"])

# 复核操作人：主任/管理合伙人、律所管理员、平台超管（不改动 SPEC 1.4.1 权限矩阵，端点级角色校验）
REVIEWER_ROLES = {"managing_partner", "admin", "super_admin"}


def _require_reviewer(request: Request, db: Session) -> User:
    user = get_current_user(request, db)
    roles = set(load_user_roles(db, user.id))
    if not roles & REVIEWER_ROLES:
        raise PermissionDeniedError("仅主任/管理员可执行律师复核")
    return user


class ReviewAction(BaseModel):
    action: str = Field(..., description="approve / reject")
    reason: str = Field("", description="驳回原因（驳回时必填）")


@router.get("/lawyers", summary="律师列表（按复核状态筛选，主任复核用）")
def list_lawyers(request: Request, status: str = "pending", db: Session = Depends(get_db)):
    _require_reviewer(request, db)
    if status not in ("pending", "approved", "rejected", "all"):
        raise DomainError("非法状态筛选", code="INVALID_STATUS")

    stmt = (
        select(User)
        .join(User.roles)
        .where(User.review_status.isnot(None))
        .order_by(User.created_at.desc())
    )
    if status != "all":
        stmt = stmt.where(User.review_status == status)
    users = db.execute(stmt).scalars().all()
    return {
        "items": [
            {
                "id": u.id,
                "username": u.username,
                "email": u.email,
                "real_name_masked": mask_name(decrypt_field(u.real_name_encrypted) or ""),
                "license_no": decrypt_field(u.license_no_encrypted) or "",
                "review_status": u.review_status,
                "created_at": u.created_at.isoformat() if u.created_at else None,
            }
            for u in users
        ]
    }


@router.post("/lawyers/{user_id}/review", summary="律师复核（通过/驳回）")
def review_lawyer(user_id: str, body: ReviewAction, request: Request,
                  db: Session = Depends(get_db)):
    reviewer = _require_reviewer(request, db)
    if body.action not in ("approve", "reject"):
        raise DomainError("非法复核动作", code="INVALID_ACTION")
    if body.action == "reject" and not body.reason.strip():
        raise DomainError("驳回必须填写原因", code="REASON_REQUIRED")

    target = db.get(User, user_id)
    if target is None:
        raise DomainError("用户不存在", code="USER_NOT_FOUND")
    if target.review_status is None:
        raise DomainError("该用户不是自注册律师，无需复核", code="NOT_SELF_REGISTERED_LAWYER")

    target.review_status = "approved" if body.action == "approve" else "rejected"
    db.commit()
    write_audit(
        db, trace_id=request.state.trace_id, actor_id=reviewer.id,
        actor_role="managing_partner", action="LAWYER_REVIEW",
        resource_type="user", resource_id=target.id,
        ip=request.client.host if request.client else None,
        detail={"target": target.username, "action": body.action,
                "reason": body.reason.strip()},
    )
    return {"message": "复核完成", "username": target.username,
            "review_status": target.review_status}
