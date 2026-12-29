"""R3-04 客户门户 MVP（SPEC V3.0 UX-04 / 原 P2-6）

安全模型：
- 客户端点必须持有 `portal:access` 权限（内置矩阵仅 client 角色拥有）
- 可见范围仅来自 `client_portal_accounts`（user ↔ client 档案绑定），不使用内部 CaseMember
- 仅暴露案件阶段进度、已终审且终审哈希绑定有效的文书、本人支付记录；不暴露草稿/批注/AI建议
- 所有详情查看、文书查看/下载与越权拒绝均显式写业务审计（中间件另记全量请求审计）
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.app.api.v1.deps import require_perms
from backend.app.audit.service import write_audit
from backend.app.core.utils import DomainError
from backend.app.db.session import get_db
from backend.app.models import (
    Case,
    Client,
    ClientPortalAccount,
    DocumentWorkspace,
    PaymentOrder,
    Role,
    User,
    UserRole,
)
from backend.app.rbac.permissions import RoleEnum

router = APIRouter(prefix="/portal", tags=["客户门户"])

STAGE_FLOW: list[tuple[str, str]] = [
    ("intake", "需求受理"),
    ("conflict", "利益冲突核查"),
    ("triage", "案件分级"),
    ("analyzing", "法律分析"),
    ("drafting", "文书起草"),
    ("review", "质量门禁"),
    ("lawyer_review", "律师终审"),
    ("delivered", "已交付"),
]
STAGE_LABELS = dict(STAGE_FLOW) | {"archived": "已归档", "blocked": "人工协同处理中"}
CLIENT_DISCLAIMER = "本内容由 AI 辅助生成，经执业律师终审确认"


class PortalAccountRequest(BaseModel):
    client_id: str = Field(..., min_length=1, max_length=64)
    user_id: str = Field(..., min_length=1, max_length=64)


def _portal_client_ids(db: Session, user_id: str) -> list[str]:
    return [
        r[0]
        for r in db.execute(select(ClientPortalAccount.client_id).where(ClientPortalAccount.user_id == user_id)).all()
    ]


def _account_view(db: Session, row: ClientPortalAccount) -> dict:
    user = db.get(User, row.user_id)
    return {
        "id": row.id,
        "user_id": row.user_id,
        "username": user.username if user else None,
        "email": user.email if user else None,
        "client_id": row.client_id,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _case_card(case: Case) -> dict:
    status_val = case.status.value if hasattr(case.status, "value") else str(case.status)
    return {
        "case_id": case.id,
        "case_no": case.case_no,
        "title": case.title,
        "status": status_val,
        "status_label": STAGE_LABELS.get(status_val, status_val),
        "created_at": case.created_at.isoformat() if case.created_at else None,
        "updated_at": case.updated_at.isoformat() if case.updated_at else None,
        "closed_at": case.closed_at.isoformat() if case.closed_at else None,
    }


def _get_bound_case(db: Session, user: User, case_id: str, request: Request) -> Case:
    bound_ids = _portal_client_ids(db, user.id)
    case = db.get(Case, case_id)
    if not case or case.client_id not in bound_ids:
        write_audit(
            db,
            trace_id=request.state.trace_id,
            actor_id=user.id,
            action="PORTAL_CASE_ACCESS_DENIED",
            resource_type="case",
            resource_id=case_id,
            result="denied",
        )
        db.commit()
        raise DomainError("案件不存在或未对当前客户开放", code="PORTAL_CASE_NOT_FOUND")
    return case


def _final_binding_valid(ws: DocumentWorkspace) -> bool:
    from hashlib import sha256

    return bool(
        ws.status == "finalized"
        and ws.final_content_sha256
        and ws.content_sha256 == ws.final_content_sha256
        and sha256(ws.content.encode("utf-8")).hexdigest() == ws.content_sha256
    )


def _linked_delivery_id(db: Session, ws: DocumentWorkspace) -> str | None:
    import json

    from backend.app.models import AgentRun

    rows = db.execute(
        select(AgentRun.result_json)
        .where(
            AgentRun.case_id == ws.case_id,
            AgentRun.agent_name == "DeliveryAgent",
            AgentRun.status == "success",
        )
        .order_by(AgentRun.started_at.desc())
        .limit(10)
    ).scalars()
    for raw in rows:
        try:
            dlv = (json.loads(raw or "{}") or {}).get("delivery_result") or {}
        except (ValueError, TypeError):
            continue
        if dlv.get("content_sha256") == ws.final_content_sha256 and dlv.get("workspace_id") in (None, ws.id):
            return dlv.get("delivery_id")
    return None


def _get_portal_doc(db: Session, user: User, ws_id: str, request: Request) -> tuple[DocumentWorkspace, Case]:
    ws = db.get(DocumentWorkspace, ws_id)
    if not ws or not _final_binding_valid(ws):
        raise DomainError("终审稿不存在或已变更", code="PORTAL_DOC_NOT_FOUND")
    case = _get_bound_case(db, user, ws.case_id, request)
    return ws, case


# ================= 律师/管理员：门户账号绑定管理 =================


@router.post("/accounts/bind", summary="将客户角色账号绑定到客户档案（律师/管理员操作）")
def bind_portal_account(
    body: PortalAccountRequest,
    request: Request,
    db: Session = Depends(get_db),
    operator: User = Depends(require_perms("client:write")),
):
    if not db.get(Client, body.client_id):
        raise DomainError("客户档案不存在", code="CLIENT_NOT_FOUND")
    target = db.get(User, body.user_id)
    if not target or not target.is_active:
        raise DomainError("目标用户不存在或已停用", code="USER_UNAVAILABLE")
    has_client_role = (
        db.execute(
            select(UserRole.user_id)
            .join(Role, Role.id == UserRole.role_id)
            .where(UserRole.user_id == target.id, Role.code == RoleEnum.CLIENT.value)
        ).first()
        is not None
    )
    if not has_client_role:
        raise DomainError("目标账号不是客户角色，不能绑定客户门户", code="PORTAL_TARGET_NOT_CLIENT")

    row = db.execute(
        select(ClientPortalAccount).where(
            ClientPortalAccount.user_id == target.id, ClientPortalAccount.client_id == body.client_id
        )
    ).scalar_one_or_none()
    if row is None:
        row = ClientPortalAccount(
            user_id=target.id,
            client_id=body.client_id,
            created_by=operator.id,
        )
        db.add(row)
        db.flush()
        write_audit(
            db,
            trace_id=request.state.trace_id,
            actor_id=operator.id,
            action="PORTAL_ACCOUNT_BIND",
            resource_type="client",
            resource_id=body.client_id,
            detail={"target_user_id": target.id},
        )
    db.commit()
    db.refresh(row)
    return _account_view(db, row)


@router.post("/accounts/unbind", summary="解绑客户门户账号与客户档案")
def unbind_portal_account(
    body: PortalAccountRequest,
    request: Request,
    db: Session = Depends(get_db),
    operator: User = Depends(require_perms("client:write")),
):
    row = db.execute(
        select(ClientPortalAccount).where(
            ClientPortalAccount.user_id == body.user_id, ClientPortalAccount.client_id == body.client_id
        )
    ).scalar_one_or_none()
    if row:
        db.delete(row)
        write_audit(
            db,
            trace_id=request.state.trace_id,
            actor_id=operator.id,
            action="PORTAL_ACCOUNT_UNBIND",
            resource_type="client",
            resource_id=body.client_id,
            detail={"target_user_id": body.user_id},
        )
        db.commit()
    return {"unbound": True}


@router.get("/accounts", summary="查询客户档案绑定的门户账号（律师/管理员）")
def list_portal_accounts(
    client_id: str = Query(...),
    db: Session = Depends(get_db),
    _: User = Depends(require_perms("client:read")),
):
    rows = db.execute(select(ClientPortalAccount).where(ClientPortalAccount.client_id == client_id)).scalars().all()
    return {"items": [_account_view(db, r) for r in rows]}


# ================= 客户角色：仅本人案件进度 / 终审稿 / 支付 =================


@router.get("/cases", summary="客户门户：我的案件列表")
def list_my_cases(
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("portal:access")),
):
    bound_ids = _portal_client_ids(db, user.id)
    if not bound_ids:
        return {"items": [], "total": 0, "bound": False}
    rows = (
        db.execute(select(Case).where(Case.client_id.in_(bound_ids)).order_by(Case.created_at.desc())).scalars().all()
    )
    return {"items": [_case_card(c) for c in rows], "total": len(rows), "bound": True}


@router.get("/cases/{case_id}", summary="客户门户：案件进度与阶段里程碑")
def get_my_case_progress(
    case_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("portal:access")),
):
    case = _get_bound_case(db, user, case_id, request)
    status_val = case.status.value if hasattr(case.status, "value") else str(case.status)
    keys = [k for k, _ in STAGE_FLOW]
    cur_idx = keys.index(status_val) if status_val in keys else (-1 if status_val == "archived" else 0)
    milestones = []
    for idx, (key, label) in enumerate(STAGE_FLOW):
        if status_val in ("delivered", "archived"):
            state = "done"
        elif status_val == "blocked":
            state = "done" if idx < cur_idx else ("blocked" if idx == cur_idx else "pending")
        else:
            state = "done" if idx < cur_idx else ("current" if idx == cur_idx else "pending")
        milestones.append({"status": key, "label": label, "state": state})
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="PORTAL_CASE_VIEW",
        resource_type="case",
        resource_id=case.id,
        detail={"status": status_val},
    )
    db.commit()
    return {**_case_card(case), "milestones": milestones, "disclaimer": CLIENT_DISCLAIMER}


@router.get("/cases/{case_id}/documents", summary="客户门户：本人案件终审文书列表（不含草稿）")
def list_my_final_documents(
    case_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("portal:access")),
):
    case = _get_bound_case(db, user, case_id, request)
    rows = (
        db.execute(
            select(DocumentWorkspace)
            .where(DocumentWorkspace.case_id == case.id, DocumentWorkspace.status == "finalized")
            .order_by(DocumentWorkspace.finalized_at.desc())
        )
        .scalars()
        .all()
    )
    valid = [w for w in rows if _final_binding_valid(w)]
    return {
        "items": [
            {
                "id": w.id,
                "case_id": w.case_id,
                "title": w.title,
                "doc_type": w.doc_type,
                "version": w.version,
                "finalized_at": w.finalized_at.isoformat() if w.finalized_at else None,
                "content_sha256": w.final_content_sha256,
            }
            for w in valid
        ]
    }


@router.get("/documents/{ws_id}", summary="客户门户：在线查看终审文书正文（校验绑定与终审哈希）")
def view_my_final_document(
    ws_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("portal:access")),
):
    ws, case = _get_portal_doc(db, user, ws_id, request)
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="PORTAL_DOC_VIEW",
        resource_type="document_workspace",
        resource_id=ws.id,
        detail={"case_id": case.id, "version": ws.version},
    )
    db.commit()
    return {
        "id": ws.id,
        "case_id": ws.case_id,
        "title": ws.title,
        "version": ws.version,
        "content": ws.content,
        "content_sha256": ws.final_content_sha256,
        "delivery_id": _linked_delivery_id(db, ws),
        "finalized_at": ws.finalized_at.isoformat() if ws.finalized_at else None,
        "disclaimer": CLIENT_DISCLAIMER,
    }


@router.get("/documents/{ws_id}/download", summary="客户门户：下载终审文书（含终审哈希与AI标识）")
def download_my_final_document(
    ws_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("portal:access")),
):
    ws, case = _get_portal_doc(db, user, ws_id, request)
    v = ws.version
    header = (
        f"{CLIENT_DISCLAIMER}\n"
        f"案件编号：{case.case_no}\n"
        f"文书标题：{ws.title}\n"
        f"终审版本：v{v} | 内容SHA-256：{ws.final_content_sha256}\n"
        f"终审时间：{ws.finalized_at.isoformat() if ws.finalized_at else ''}\n\n"
    )
    payload = (header + ws.content).encode("utf-8")
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="PORTAL_DOC_DOWNLOAD",
        resource_type="document_workspace",
        resource_id=ws.id,
        detail={"case_id": case.id, "version": ws.version},
    )
    db.commit()
    filename = f"{ws.title}_终审_v{ws.version}.txt"
    return Response(
        content=payload,
        media_type="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
            "X-Content-Sha256": str(ws.final_content_sha256),
            "X-Final-Binding-Valid": "true",
        },
    )


def _payment_view(o: PaymentOrder) -> dict:
    return {
        "id": o.id,
        "order_no": o.order_no,
        "case_id": o.case_id,
        "subject": o.subject,
        "amount": str(o.amount),
        "status": o.status,
        "paid_at": o.paid_at.isoformat() if o.paid_at else None,
        "refund_amount": str(o.refund_amount) if o.refund_amount is not None else None,
        "refunded_at": o.refunded_at.isoformat() if o.refunded_at else None,
        "created_at": o.created_at.isoformat() if o.created_at else None,
    }


@router.get("/payments", summary="客户门户：本人支付与退款记录")
def list_my_payments(
    request: Request,
    case_id: str | None = Query(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("portal:access")),
):
    bound_ids = _portal_client_ids(db, user.id)
    if not bound_ids:
        return {"items": [], "total": 0}
    stmt = select(PaymentOrder)
    if case_id:
        _get_bound_case(db, user, case_id, request)
        stmt = stmt.where(PaymentOrder.case_id == case_id)
    else:
        own_case_ids = [r[0] for r in db.execute(select(Case.id).where(Case.client_id.in_(bound_ids))).all()]
        conds = [PaymentOrder.client_id.in_(bound_ids)]
        if own_case_ids:
            conds.append(PaymentOrder.case_id.in_(own_case_ids))
        stmt = stmt.where(or_(*conds))
    rows = db.execute(stmt.order_by(PaymentOrder.created_at.desc())).scalars().all()
    return {"items": [_payment_view(o) for o in rows], "total": len(rows)}
