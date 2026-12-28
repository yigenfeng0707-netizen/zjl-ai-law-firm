"""站内通知与可选邮件投递服务（UX-03）

- 站内信落 notifications 表即视为必达；按 (recipient_id, dedup_key) 幂等去重；
- 通知标题/正文统一经 desensitize 脱敏，绝不把涉密原文或完整案卷写入通知；
- 邮件可选（notify_email_enabled + smtp_host 配置后启用）：投递失败指数退避重试，支持人工强制重发。
"""

from __future__ import annotations

import smtplib
from collections.abc import Callable
from datetime import timedelta
from email.message import EmailMessage
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.core.config import get_settings
from backend.app.core.utils import DomainError, utcnow
from backend.app.crypto.service import desensitize
from backend.app.models import (
    CaseMember,
    Notification,
    NotificationEmailDelivery,
    Role,
    User,
    UserRole,
)

logger = structlog.get_logger(__name__)

EmailTransport = Callable[[str, str, str], None]


def notify_user(
    db: Session,
    *,
    recipient_id: str,
    type: str,
    title: str,
    body: str | None = None,
    link_url: str | None = None,
    case_id: str | None = None,
    dedup_key: str | None = None,
    email: bool = False,
    commit: bool = True,
) -> Notification:
    from backend.app.tenant.context import get_current_tenant_id, tenant_context

    settings = get_settings()
    safe_title = (desensitize(title) or "")[:255]
    safe_body = (desensitize(body) or "")[:1000] if body else None
    user = db.get(User, recipient_id, execution_options={"skip_tenant_filter": True})
    ntf_tid = (user.tenant_id if user else None) or get_current_tenant_id()

    with tenant_context(ntf_tid):
        if dedup_key:
            existing = db.execute(
                select(Notification)
                .where(
                    Notification.recipient_id == recipient_id,
                    Notification.dedup_key == dedup_key,
                )
                .execution_options(skip_tenant_filter=True)
            ).scalar_one_or_none()
            if existing is not None:
                return existing

        ntf = Notification(
            tenant_id=ntf_tid,
            recipient_id=recipient_id,
            type=type[:32],
            title=safe_title,
            body=safe_body,
            link_url=link_url[:512] if link_url else None,
            case_id=case_id,
            dedup_key=dedup_key,
        )
        db.add(ntf)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            if dedup_key:
                existing = db.execute(
                    select(Notification)
                    .where(
                        Notification.recipient_id == recipient_id,
                        Notification.dedup_key == dedup_key,
                    )
                    .execution_options(skip_tenant_filter=True)
                ).scalar_one_or_none()
                if existing is not None:
                    return existing
            raise

        if email and settings.notify_email_enabled and user and user.email:
            delivery = NotificationEmailDelivery(
                tenant_id=ntf_tid,
                notification_id=ntf.id,
                to_email=user.email,
                subject=f"【紫荆莲AI律所】{safe_title}"[:255],
                status="pending",
                attempts=0,
                max_attempts=max(1, int(settings.notify_email_max_attempts)),
                next_retry_at=utcnow(),
            )
            db.add(delivery)

    if commit:
        db.commit()
        db.refresh(ntf)
    return ntf


def emit_notification(**kwargs: Any) -> Notification | None:
    """独立会话投递通知，供 Agent/Celery/支付回调等钩子调用；失败仅记日志不阻断主流程"""
    from backend.app.db.session import get_session_sync

    db = get_session_sync()
    try:
        return notify_user(db, **kwargs)
    except Exception as e:  # noqa: BLE001
        logger.warning("notification_emit_failed", type=kwargs.get("type"), error=str(e)[:200])
        return None
    finally:
        db.close()


def resolve_recipient_ids(
    db: Session,
    *,
    user_ids: list[str] | None = None,
    case_id: str | None = None,
    role_codes: list[str] | None = None,
    case_approvers_only: bool = False,
) -> list[str]:
    out: set[str] = set(user_ids or [])
    if case_id:
        conds = [CaseMember.case_id == case_id, CaseMember.can_read.is_(True)]
        if case_approvers_only:
            conds.append(CaseMember.can_approve.is_(True))
        out.update(r[0] for r in db.execute(select(CaseMember.user_id).where(*conds)).all())
    if role_codes:
        rows = db.execute(
            select(UserRole.user_id)
            .join(Role, Role.id == UserRole.role_id)
            .join(User, User.id == UserRole.user_id)
            .where(Role.code.in_(role_codes), User.is_active.is_(True))
        ).all()
        out.update(r[0] for r in rows)
    return sorted(out)


def notify_many(
    db: Session,
    recipient_ids: list[str],
    *,
    commit: bool = True,
    **kwargs: Any,
) -> list[Notification]:
    created: list[Notification] = []
    seen: set[tuple[str, str | None]] = set()
    for uid in recipient_ids:
        key = (uid, kwargs.get("dedup_key"))
        if key in seen:
            continue
        seen.add(key)
        try:
            created.append(notify_user(db, recipient_id=uid, commit=False, **kwargs))
        except Exception as e:  # noqa: BLE001 单个收件人异常不影响其余收件人
            db.rollback()
            logger.warning("notify_many_skip_recipient", recipient_id=uid, error=str(e)[:120])
    if commit:
        db.commit()
    return created


def notify_case_event(
    case_id: str,
    *,
    type: str,
    title: str,
    body: str | None = None,
    link_url: str | None = None,
    dedup_key: str | None = None,
    role_fallback: list[str] | None = None,
) -> int:
    """向案件成员（若无成员配置则回退到指定角色）投递案件事件通知，返回触达人数"""
    from backend.app.db.session import get_session_sync

    db = get_session_sync()
    try:
        user_ids = resolve_recipient_ids(db, case_id=case_id, case_approvers_only=(type == "pending_review"))
        if not user_ids and role_fallback:
            user_ids = resolve_recipient_ids(db, role_codes=role_fallback)
        link = link_url or f"/cases/{case_id}"
        rows = notify_many(
            db,
            user_ids,
            type=type,
            title=title,
            body=body,
            link_url=link,
            case_id=case_id,
            dedup_key=dedup_key,
        )
        return len(rows)
    except Exception as e:  # noqa: BLE001
        logger.warning("notify_case_event_failed", case_id=case_id, error=str(e)[:200])
        return 0
    finally:
        db.close()


def _smtp_transport(to_email: str, subject: str, body_text: str) -> None:
    s = get_settings()
    msg = EmailMessage()
    msg["From"] = s.smtp_from or s.smtp_user
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.set_content(body_text)
    if s.smtp_use_ssl:
        with smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, timeout=15) as smtp:
            if s.smtp_user and s.smtp_password:
                smtp.login(s.smtp_user, s.smtp_password)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=15) as smtp:
            if s.smtp_user and s.smtp_password:
                smtp.starttls()
                smtp.login(s.smtp_user, s.smtp_password)
            smtp.send_message(msg)


def send_pending_emails(
    db: Session,
    *,
    transport: EmailTransport | None = None,
    limit: int = 50,
) -> dict[str, int]:
    """处理到期邮件队列（含失败退避重试）；transport 可注入用于测试/演练"""
    send = transport or _smtp_transport
    now = utcnow()
    rows = (
        db.execute(
            select(NotificationEmailDelivery)
            .where(
                NotificationEmailDelivery.status.in_(["pending", "failed"]),
                NotificationEmailDelivery.attempts < NotificationEmailDelivery.max_attempts,
                (NotificationEmailDelivery.next_retry_at.is_(None)) | (NotificationEmailDelivery.next_retry_at <= now),
            )
            .order_by(NotificationEmailDelivery.created_at.asc())
            .limit(limit)
        )
        .scalars()
        .all()
    )
    sent = failed = 0
    for d in rows:
        d.attempts = (d.attempts or 0) + 1
        ntf = db.get(Notification, d.notification_id)
        body_text = f"{ntf.title}\n\n{ntf.body or ''}\n\n详情：{ntf.link_url or ''}\n\n【系统通知】"
        try:
            send(d.to_email, d.subject, body_text)
            d.status = "sent"
            d.sent_at = now
            d.last_error = None
            d.next_retry_at = None
            sent += 1
        except Exception as e:  # noqa: BLE001 记录失败原因并安排重试
            d.status = "failed"
            d.last_error = str(e)[:500]
            if d.attempts >= d.max_attempts:
                d.next_retry_at = None
            else:
                d.next_retry_at = now + timedelta(minutes=2 ** min(d.attempts, 6))
            failed += 1
    db.commit()
    return {"processed": len(rows), "sent": sent, "failed": failed}


def retry_email_delivery(
    db: Session, delivery_id: str, *, transport: EmailTransport | None = None
) -> NotificationEmailDelivery:
    """人工重发失败邮件：重置 attempts 并立即投递一次（若注入 transport 则同步执行）"""
    d = db.get(NotificationEmailDelivery, delivery_id)
    if not d:
        raise DomainError("邮件投递记录不存在", code="EMAIL_DELIVERY_NOT_FOUND")
    d.attempts = 0
    d.status = "pending"
    d.next_retry_at = utcnow()
    db.commit()
    if transport is not None:
        send_pending_emails(db, transport=transport, limit=1)
        db.refresh(d)
    return d


def notification_view(n: Notification) -> dict[str, Any]:
    return {
        "id": n.id,
        "type": n.type,
        "title": n.title,
        "body": n.body,
        "link_url": n.link_url,
        "case_id": n.case_id,
        "is_read": n.read_at is not None,
        "read_at": n.read_at.isoformat() if n.read_at else None,
        "created_at": n.created_at.isoformat() if n.created_at else None,
    }
