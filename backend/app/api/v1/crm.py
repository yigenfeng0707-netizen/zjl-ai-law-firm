"""CRM API（客户档案 / 工单 / 回访）"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.api.v1.deps import require_perms
from backend.app.crm import service as crm
from backend.app.crypto.service import decrypt_field
from backend.app.db.session import get_db
from backend.app.models import Client, ClientProfile, Followup, Ticket, User

router = APIRouter(tags=["CRM"])


# ================= 客户档案 =================


@router.get("/crm/profiles", summary="客户档案列表")
def list_profiles(
    tier: str | None = None,
    q: str | None = None,
    user: User = Depends(require_perms("crm:read")),
    db: Session = Depends(get_db),
):
    stmt = select(ClientProfile, Client).join(Client, Client.id == ClientProfile.client_id)
    if tier:
        stmt = stmt.where(ClientProfile.tier == tier)
    rows = db.execute(stmt.order_by(ClientProfile.created_at.desc()).limit(200)).all()
    out = []
    for profile, client in rows:
        name = decrypt_field(client.name_encrypted) or ""
        if q and q not in name and q not in (client.org_name or ""):
            continue
        focus = []
        if profile.focus_areas:
            try:
                focus = json.loads(profile.focus_areas)
            except ValueError:
                focus = []
        out.append(
            {
                "client_id": client.id,
                "name": name,
                "org_name": client.org_name,
                "is_enterprise": client.is_enterprise,
                "source_channel": profile.source_channel,
                "tier": profile.tier,
                "focus_areas": focus,
                "owner_user_id": profile.owner_user_id,
                "last_contact_at": profile.last_contact_at.isoformat() if profile.last_contact_at else None,
            }
        )
    return {"items": out, "total": len(out)}


class ProfileUpsert(BaseModel):
    client_id: str
    source_channel: str | None = None
    focus_areas: list[str] | None = None
    tier: str | None = Field(None, pattern="^[ABC]$")


@router.post("/crm/profiles", summary="创建/更新客户档案")
def upsert_profile(
    body: ProfileUpsert, user: User = Depends(require_perms("crm:write")), db: Session = Depends(get_db)
):
    if not db.get(Client, body.client_id):
        from backend.app.core.utils import DomainError

        raise DomainError("客户不存在", code="CLIENT_NOT_FOUND")
    profile = crm.upsert_profile(
        db,
        body.client_id,
        source_channel=body.source_channel,
        focus_areas=body.focus_areas,
        tier=body.tier,
    )
    db.commit()
    return {"client_id": body.client_id, "tier": profile.tier, "source_channel": profile.source_channel}


@router.get("/crm/clients/{client_id}/timeline", summary="客户时间线（哈希链校验）")
def client_timeline(client_id: str, user: User = Depends(require_perms("crm:read")), db: Session = Depends(get_db)):
    from backend.app.core.utils import DomainError
    from backend.app.models import ClientTimeline

    if not db.get(Client, client_id):
        raise DomainError("客户不存在", code="CLIENT_NOT_FOUND")

    rows = (
        db.execute(
            select(ClientTimeline)
            .where(ClientTimeline.client_id == client_id)
            .order_by(ClientTimeline.created_at.desc())
            .limit(100)
        )
        .scalars()
        .all()
    )
    items = [
        {
            "id": r.id,
            "event_type": r.event_type,
            "content": decrypt_field(r.content_encrypted) or "",
            "actor_id": r.actor_id,
            "record_hash": r.record_hash[:16],
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]
    return {"items": items, "integrity": crm.verify_timeline(db, client_id)}


# ================= 工单 =================


class TicketCreate(BaseModel):
    client_id: str
    title: str = Field(min_length=2, max_length=255)
    description: str = Field(min_length=2)
    type: str = "consult"
    priority: str = "mid"
    case_id: str | None = None


@router.post("/crm/tickets", summary="创建工单")
def create_ticket(body: TicketCreate, user: User = Depends(require_perms("crm:write")), db: Session = Depends(get_db)):
    ticket = crm.create_ticket(
        db, user, body.client_id, body.title, body.description, body.type, body.priority, body.case_id
    )
    db.commit()
    return {
        "ticket_id": ticket.id,
        "ticket_no": ticket.no if hasattr(ticket, "no") else ticket.ticket_no,
        "status": ticket.status,
    }


@router.get("/crm/tickets", summary="工单列表")
def list_tickets(
    status: str | None = None,
    type: str | None = None,
    user: User = Depends(require_perms("crm:read")),
    db: Session = Depends(get_db),
):
    stmt = select(Ticket)
    if status:
        stmt = stmt.where(Ticket.status == status)
    if type:
        stmt = stmt.where(Ticket.type == type)
    rows = db.execute(stmt.order_by(Ticket.created_at.desc()).limit(200)).scalars().all()
    return {
        "items": [
            {
                "id": t.id,
                "ticket_no": t.ticket_no,
                "client_id": t.client_id,
                "case_id": t.case_id,
                "type": t.type,
                "status": t.status,
                "priority": t.priority,
                "title": t.title,
                "assigned_to": t.assigned_to,
                "created_at": t.created_at.isoformat() if t.created_at else None,
            }
            for t in rows
        ]
    }


@router.get("/crm/tickets/{ticket_id}", summary="工单详情（含流转事件）")
def ticket_detail(ticket_id: str, user: User = Depends(require_perms("crm:read")), db: Session = Depends(get_db)):
    t = db.get(Ticket, ticket_id)
    if not t:
        from backend.app.core.utils import DomainError

        raise DomainError("工单不存在", code="TICKET_NOT_FOUND")
    return {
        "id": t.id,
        "ticket_no": t.ticket_no,
        "client_id": t.client_id,
        "case_id": t.case_id,
        "type": t.type,
        "status": t.status,
        "priority": t.priority,
        "title": t.title,
        "description": decrypt_field(t.description_encrypted) or "",
        "assigned_to": t.assigned_to,
        "created_at": t.created_at.isoformat() if t.created_at else None,
        "resolved_at": t.resolved_at.isoformat() if t.resolved_at else None,
        "closed_at": t.closed_at.isoformat() if t.closed_at else None,
        "events": crm.ticket_events(db, ticket_id),
        "transitions": {k: sorted(v) for k, v in crm.TICKET_TRANSITIONS.items()},
    }


class TicketAction(BaseModel):
    action: str  # accept / resolve / reject / close
    comment: str | None = None


@router.post("/crm/tickets/{ticket_id}/actions", summary="工单状态迁移（状态机校验）")
def ticket_action(
    ticket_id: str, body: TicketAction, user: User = Depends(require_perms("crm:write")), db: Session = Depends(get_db)
):
    ticket = crm.transition_ticket(db, user, ticket_id, body.action, body.comment)
    db.commit()
    return {"ticket_id": ticket.id, "status": ticket.status}


# ================= 回访 =================


@router.get("/crm/followups", summary="回访任务列表")
def list_followups(
    status: str | None = None, user: User = Depends(require_perms("crm:read")), db: Session = Depends(get_db)
):
    stmt = select(Followup)
    if status:
        stmt = stmt.where(Followup.status == status)
    rows = db.execute(stmt.order_by(Followup.due_at.asc()).limit(200)).scalars().all()
    return {
        "items": [
            {
                "id": f.id,
                "client_id": f.client_id,
                "case_id": f.case_id,
                "assigned_to": f.assigned_to,
                "status": f.status,
                "due_at": f.due_at.isoformat() if f.due_at else None,
            }
            for f in rows
        ]
    }


class FollowupRecordCreate(BaseModel):
    method: str  # phone / wechat / visit
    summary: str = Field(min_length=2)
    satisfaction_score: int = Field(ge=1, le=5)


@router.post("/crm/followups/{followup_id}/record", summary="提交回访记录（满意度 1-5）")
def record_followup(
    followup_id: str,
    body: FollowupRecordCreate,
    user: User = Depends(require_perms("crm:followup")),
    db: Session = Depends(get_db),
):
    fup = crm.record_followup(db, user, followup_id, body.method, body.summary, body.satisfaction_score)
    db.commit()
    return {"followup_id": fup.id, "status": fup.status}


@router.get("/crm/stats", summary="CRM 概览（工单/回访统计）")
def crm_stats(user: User = Depends(require_perms("crm:read")), db: Session = Depends(get_db)):
    open_tickets = db.execute(
        select(func.count()).select_from(Ticket).where(Ticket.status.in_(["open", "accepted"]))
    ).scalar()
    pending_followups = db.execute(
        select(func.count()).select_from(Followup).where(Followup.status == "pending")
    ).scalar()
    return {"open_tickets": open_tickets, "pending_followups": pending_followups}
