"""通知中心 API（R3-03 UX-03）：列表、未读数、标记已读、邮件重发"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from backend.app.api.v1.deps import get_current_user, require_perms
from backend.app.core.utils import DomainError, utcnow
from backend.app.db.session import get_db
from backend.app.models import Notification, NotificationEmailDelivery, User
from backend.app.notify.service import notification_view, retry_email_delivery, send_pending_emails

router = APIRouter(prefix="/notifications", tags=["通知中心"])


@router.get("", summary="我的通知列表（含未读数）")
def list_notifications(
    unread_only: bool = Query(False),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    conds = [Notification.recipient_id == user.id]
    if unread_only:
        conds.append(Notification.read_at.is_(None))
    total = db.execute(select(func.count(Notification.id)).where(*conds)).scalar() or 0
    unread_count = (
        db.execute(
            select(func.count(Notification.id)).where(
                Notification.recipient_id == user.id, Notification.read_at.is_(None)
            )
        ).scalar()
        or 0
    )
    rows = (
        db.execute(
            select(Notification)
            .where(*conds)
            .order_by(Notification.created_at.desc(), Notification.id.desc())
            .offset(offset)
            .limit(limit)
        )
        .scalars()
        .all()
    )
    return {"items": [notification_view(n) for n in rows], "total": total, "unread_count": unread_count}


@router.get("/unread-count", summary="未读通知数（前端顶栏轮询）")
def unread_count(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    count = (
        db.execute(
            select(func.count(Notification.id)).where(
                Notification.recipient_id == user.id, Notification.read_at.is_(None)
            )
        ).scalar()
        or 0
    )
    return {"unread_count": count}


@router.post("/{notification_id}/read", summary="标记单条通知已读")
def mark_read(
    notification_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    n = db.get(Notification, notification_id)
    if not n or n.recipient_id != user.id:
        raise DomainError("通知不存在", code="NOTIFICATION_NOT_FOUND")
    if n.read_at is None:
        n.read_at = utcnow()
        db.commit()
        db.refresh(n)
    return notification_view(n)


@router.post("/read-all", summary="全部标记已读")
def mark_all_read(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    db.execute(
        update(Notification)
        .where(Notification.recipient_id == user.id, Notification.read_at.is_(None))
        .values(read_at=utcnow())
    )
    db.commit()
    return {"ok": True}


@router.post("/emails/dispatch", summary="触发一次待投递/失败重试邮件队列处理（管理员）")
def dispatch_emails(
    db: Session = Depends(get_db),
    _admin: User = Depends(require_perms("system:admin")),
):
    return send_pending_emails(db)


@router.post("/emails/{delivery_id}/retry", summary="人工重发失败邮件")
def retry_email(
    delivery_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    d = db.get(NotificationEmailDelivery, delivery_id)
    if not d:
        raise DomainError("邮件投递记录不存在", code="EMAIL_DELIVERY_NOT_FOUND")
    n = db.get(Notification, d.notification_id)
    from backend.app.rbac.service import has_permission

    if not n or (n.recipient_id != user.id and not has_permission(db, user, "system:admin")):
        raise DomainError("无权操作该邮件投递记录", code="PERMISSION_DENIED")
    return {"id": retry_email_delivery(db, delivery_id).id, "status": "pending"}
