"""CRM 服务层（专家团设计：工单状态机 / 时间线哈希链 / 回访自动化）"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.core.utils import DomainError, gen_id, utcnow
from backend.app.crypto.service import decrypt_field, encrypt_field
from backend.app.models import (
    Case,
    Client,
    ClientContact,
    ClientProfile,
    ClientTimeline,
    Followup,
    FollowupRecord,
    Ticket,
    TicketEvent,
    User,
)

# 工单状态机：合法迁移表（非法迁移一律 DomainError）
TICKET_TRANSITIONS: dict[str, set[str]] = {
    "open": {"accepted", "rejected"},
    "accepted": {"resolved"},
    "resolved": {"closed"},  # 客户确认或 7 日自动关闭
    "rejected": {"closed"},
    "closed": set(),
}
TICKET_TERMINAL = {"closed"}


# ================= 时间线（只追加 + 哈希链） =================


def append_timeline(
    db: Session, client_id: str, event_type: str, content: str, actor_id: str | None = None
) -> ClientTimeline:
    prev = db.execute(
        select(ClientTimeline.record_hash)
        .where(ClientTimeline.client_id == client_id)
        .order_by(ClientTimeline.created_at.desc())
        .limit(1)
    ).scalar()
    prev_hash = prev or "GENESIS"
    # 哈希只覆盖业务字段（时间戳因时区表示存取漂移，不参与哈希）
    record_hash = hashlib.sha256(f"{client_id}|{event_type}|{content}|{actor_id}|{prev_hash}".encode()).hexdigest()
    row = ClientTimeline(
        id=gen_id("tl_"),
        client_id=client_id,
        event_type=event_type,
        content_encrypted=encrypt_field(content),
        actor_id=actor_id,
        prev_hash=prev_hash,
        record_hash=record_hash,
    )
    db.add(row)
    return row


def verify_timeline(db: Session, client_id: str) -> dict:
    rows = (
        db.execute(
            select(ClientTimeline)
            .where(ClientTimeline.client_id == client_id)
            .order_by(ClientTimeline.created_at.asc())
        )
        .scalars()
        .all()
    )
    prev = "GENESIS"
    for r in rows:
        content = decrypt_field(r.content_encrypted) or ""
        expect = hashlib.sha256(f"{r.client_id}|{r.event_type}|{content}|{r.actor_id}|{prev}".encode()).hexdigest()
        if expect != r.record_hash:
            return {"intact": False, "broken_at": r.id}
        prev = r.record_hash
    return {"intact": True, "count": len(rows)}


# ================= 工单 =================


def create_ticket(
    db: Session,
    user: User,
    client_id: str,
    title: str,
    description: str,
    type_: str = "consult",
    priority: str = "mid",
    case_id: str | None = None,
) -> Ticket:
    if type_ not in ("consult", "complaint", "service"):
        raise DomainError("工单类型必须是 consult/complaint/service")
    if priority not in ("low", "mid", "high"):
        raise DomainError("优先级必须是 low/mid/high")
    if not db.get(Client, client_id):
        raise DomainError("客户不存在", code="CLIENT_NOT_FOUND")
    if case_id and not db.get(Case, case_id):
        raise DomainError("案件不存在", code="CASE_NOT_FOUND")
    ticket = Ticket(
        id=gen_id("tkt_"),
        ticket_no=f"ZJL-TKT-{datetime.now().strftime('%Y%m%d')}-{uuid_hex()}",
        client_id=client_id,
        case_id=case_id,
        type=type_,
        status="open",
        priority=priority,
        title=title,
        description_encrypted=encrypt_field(description),
        created_by=user.id,
    )
    db.add(ticket)
    db.flush()
    db.add(
        TicketEvent(
            id=gen_id("tev_"),
            ticket_id=ticket.id,
            to_status="open",
            action="create",
            actor_id=user.id,
        )
    )
    append_timeline(db, client_id, "ticket_created", f"创建工单：{title}", user.id)
    return ticket


def uuid_hex() -> str:
    import uuid

    return uuid.uuid4().hex[:8].upper()


def transition_ticket(db: Session, user: User, ticket_id: str, action: str, comment: str | None = None) -> Ticket:
    """action: accept / resolve / reject / close（自动记录事件+时间戳）"""
    ticket = db.get(Ticket, ticket_id)
    if not ticket:
        raise DomainError("工单不存在", code="TICKET_NOT_FOUND")
    action_to_status = {"accept": "accepted", "resolve": "resolved", "reject": "rejected", "close": "closed"}
    if action not in action_to_status:
        raise DomainError(f"非法动作：{action}")
    to_status = action_to_status[action]
    if to_status not in TICKET_TRANSITIONS.get(ticket.status, set()):
        raise DomainError(f"工单状态 {ticket.status} 不允许迁移到 {to_status}")
    if to_status == "accepted":
        ticket.assigned_to = user.id
    if to_status == "resolved":
        ticket.resolved_at = utcnow()
    if to_status == "closed":
        ticket.closed_at = utcnow()
    db.add(
        TicketEvent(
            id=gen_id("tev_"),
            ticket_id=ticket.id,
            from_status=ticket.status,
            to_status=to_status,
            action=action,
            comment=comment,
            actor_id=user.id,
        )
    )
    ticket.status = to_status
    if to_status == "closed" and ticket.case_id:
        # 工单关闭也补一条客户时间线
        append_timeline(db, ticket.client_id, "ticket_closed", f"工单关闭：{ticket.title}", user.id)
    return ticket


def ticket_events(db: Session, ticket_id: str) -> list[dict]:
    rows = (
        db.execute(select(TicketEvent).where(TicketEvent.ticket_id == ticket_id).order_by(TicketEvent.created_at.asc()))
        .scalars()
        .all()
    )
    return [
        {
            "id": r.id,
            "from_status": r.from_status,
            "to_status": r.to_status,
            "action": r.action,
            "comment": r.comment,
            "actor_id": r.actor_id,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


# ================= 客户档案 =================


def upsert_profile(db: Session, client_id: str, **fields) -> ClientProfile:
    profile = db.execute(select(ClientProfile).where(ClientProfile.client_id == client_id)).scalar_one_or_none()
    if not profile:
        profile = ClientProfile(id=gen_id("prof_"), client_id=client_id)
        db.add(profile)
    for key in ("source_channel", "tier", "owner_user_id"):
        if key in fields and fields[key] is not None:
            setattr(profile, key, fields[key])
    if "focus_areas" in fields and fields["focus_areas"] is not None:
        profile.focus_areas = json.dumps(fields["focus_areas"], ensure_ascii=False)
    if "last_contact_at" in fields and fields["last_contact_at"] is not None:
        profile.last_contact_at = fields["last_contact_at"]
    return profile


def add_contact(
    db: Session,
    client_id: str,
    name: str,
    phone: str | None = None,
    email: str | None = None,
    title: str | None = None,
    is_primary: bool = False,
) -> ClientContact:
    contact = ClientContact(
        id=gen_id("ct_"),
        client_id=client_id,
        name_encrypted=encrypt_field(name),
        phone_encrypted=encrypt_field(phone),
        email_encrypted=encrypt_field(email),
        title=title,
        is_primary=is_primary,
    )
    db.add(contact)
    return contact


# ================= 回访自动化 =================


def create_followup_for_case(db: Session, case_id: str, assigned_to: str | None = None) -> Followup:
    """结案/交付后自动创建回访任务（3 日内跟进）——幂等：一案一任务"""
    case = db.get(Case, case_id)
    if not case:
        raise DomainError("案件不存在", code="CASE_NOT_FOUND")
    existing = db.execute(select(Followup).where(Followup.case_id == case_id)).scalar_one_or_none()
    if existing:
        return existing
    fup = Followup(
        id=gen_id("fup_"),
        client_id=case.client_id,
        case_id=case_id,
        assigned_to=assigned_to,
        due_at=utcnow() + timedelta(days=3),
        status="pending",
    )
    db.add(fup)
    append_timeline(db, case.client_id, "followup_created", "结案回访任务已创建（3 日内跟进）")
    return fup


def record_followup(
    db: Session, user: User, followup_id: str, method: str, summary: str, satisfaction_score: int
) -> Followup:
    if method not in ("phone", "wechat", "visit"):
        raise DomainError("回访方式必须是 phone/wechat/visit")
    if not 1 <= satisfaction_score <= 5:
        raise DomainError("满意度必须 1-5 分")
    fup = db.get(Followup, followup_id)
    if not fup:
        raise DomainError("回访任务不存在", code="FOLLOWUP_NOT_FOUND")
    if fup.status == "done":
        raise DomainError("回访已完成，禁止重复提交")
    db.add(
        FollowupRecord(
            id=gen_id("fur_"),
            followup_id=fup.id,
            method=method,
            summary=summary,
            satisfaction_score=satisfaction_score,
            recorded_by=user.id,
        )
    )
    fup.status = "done"
    profile = db.execute(select(ClientProfile).where(ClientProfile.client_id == fup.client_id)).scalar_one_or_none()
    if profile:
        profile.last_contact_at = utcnow()
    append_timeline(
        db,
        fup.client_id,
        "followup_done",
        f"回访完成（{method}，满意度 {satisfaction_score}/5）：{summary[:80]}",
        user.id,
    )
    return fup
