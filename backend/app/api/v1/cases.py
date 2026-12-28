"""案件端点：创建/列表/详情/成员分配（RBAC + 行级权限 + 幂等）"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.v1.deps import require_perms
from backend.app.audit.service import write_audit
from backend.app.core.utils import DomainError, PermissionDeniedError
from backend.app.crypto.service import decrypt_field, encrypt_field, mask_name
from backend.app.db.session import get_db
from backend.app.models import Case, CaseMember, CaseRiskLevel, CaseStatus, Client, User
from backend.app.rbac.service import can_approve_case, is_lawyer, visible_case_ids
from backend.app.schemas import CaseAssignRequest, CaseCreateRequest, CaseView, ClientCreateRequest, ClientView

router = APIRouter(prefix="/cases", tags=["案件"])


def _next_case_no(db: Session) -> str:
    from sqlalchemy import func, text

    from backend.app.tenant.context import get_current_tenant_id

    year = _now_year()
    tid = get_current_tenant_id()
    if db.get_bind().dialect.name == "postgresql":
        # 事务级咨询锁：同租户同年份串行分配编号，防止并发建案生成重复 case_no 撞复合唯一约束
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"case_no:{tid}:{year}"})
    count = db.execute(select(func.count(Case.id)).where(Case.case_no.like(f"ZJL-{year}%"))).scalar() or 0
    return f"ZJL-{year}-{count + 1:05d}"


def _now_year() -> int:
    from datetime import UTC, datetime

    return datetime.now(UTC).year


# ================= 客户 =================


@router.post("/clients", response_model=ClientView, summary="创建客户（涉密字段加密入库）")
def create_client(
    body: ClientCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("client:write")),
):
    client = Client(
        name_encrypted=encrypt_field(body.name),
        id_card_encrypted=encrypt_field(body.id_card),
        contact_encrypted=encrypt_field(body.contact),
        org_name=body.org_name,
        is_enterprise=body.is_enterprise,
        level="secret",
    )
    db.add(client)
    db.flush()
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="CLIENT_CREATE",
        resource_type="client",
        resource_id=client.id,
        detail={"is_enterprise": body.is_enterprise},
    )
    db.commit()
    db.refresh(client)
    return ClientView(
        id=client.id,
        name_masked=mask_name(decrypt_field(client.name_encrypted) or ""),
        is_enterprise=client.is_enterprise,
        org_name=client.org_name,
    )


# ================= 案件 =================


@router.post("", response_model=CaseView, summary="创建案件（自动编号 + 初始成员）")
def create_case(
    body: CaseCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:write")),
):
    client = db.get(Client, body.client_id)
    if not client:
        raise DomainError("客户不存在", code="CLIENT_NOT_FOUND")

    from sqlalchemy import func

    from backend.app.models import Tenant
    from backend.app.tenant.context import get_current_tenant_id

    cur_tid = get_current_tenant_id()
    tenant = db.get(Tenant, cur_tid)
    if tenant is not None and tenant.max_cases > 0:
        n_cases = db.execute(select(func.count(Case.id))).scalar() or 0
        if n_cases >= tenant.max_cases:
            raise DomainError("租户案件数配额已满", code="TENANT_QUOTA_EXCEEDED")

    try:
        risk = CaseRiskLevel(body.risk_level)
    except ValueError:
        raise DomainError("非法风险等级", code="INVALID_RISK_LEVEL") from None

    case = Case(
        case_no=_next_case_no(db),
        title=body.title,
        client_id=client.id,
        status=CaseStatus.INTAKE,
        risk_level=risk,
        force_manual=body.force_manual,
        description=body.description,
        level=body.level,
    )
    db.add(case)
    db.flush()
    # 创建人默认为承办（可写；审批权需持证律师再授予）
    db.add(
        CaseMember(
            case_id=case.id,
            user_id=user.id,
            role_in_case="创建人",
            can_read=True,
            can_write=True,
            can_approve=is_lawyer(db, user),
        )
    )
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="CASE_CREATE",
        resource_type="case",
        resource_id=case.id,
        detail={"case_no": case.case_no, "risk": risk.value, "level": body.level, "force_manual": case.force_manual},
    )
    db.commit()
    db.refresh(case)
    return case


@router.get("", summary="案件列表（行级权限过滤）")
def list_cases(
    request: Request,
    offset: int = 0,
    limit: int = 50,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:read")),
):
    ids = visible_case_ids(db, user)
    stmt = select(Case).order_by(Case.created_at.desc()).offset(offset).limit(min(limit, 200))
    if ids is not None:
        stmt = stmt.where(Case.id.in_(ids))
    rows = db.execute(stmt).scalars().all()
    return {
        "total_visible": None if ids is None else len(ids),
        "items": [CaseView.model_validate(c) for c in rows],
    }


@router.get("/{case_id}", summary="案件详情（行级权限拦截）")
def get_case(
    case_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:read")),
):
    from backend.app.rbac.service import can_access_case

    if not can_access_case(db, user, case_id):
        # 越权尝试必须留痕
        write_audit(
            db,
            trace_id=request.state.trace_id,
            actor_id=user.id,
            action="CASE_ACCESS_DENIED",
            resource_type="case",
            resource_id=case_id,
            result="denied",
        )
        db.commit()
        raise PermissionDeniedError("无权访问该案件")
    case = db.get(Case, case_id)
    if not case:
        raise DomainError("案件不存在", code="CASE_NOT_FOUND")
    return CaseView.model_validate(case)


@router.post("/{case_id}/members", summary="分配案件成员（行级权限授予）")
def assign_member(
    case_id: str,
    body: CaseAssignRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:assign")),
):
    case = db.get(Case, case_id)
    if not case:
        raise DomainError("案件不存在", code="CASE_NOT_FOUND")
    target = db.get(User, body.user_id)
    if not target or not target.is_active:
        raise DomainError("目标用户不可用", code="USER_UNAVAILABLE")
    if body.can_approve and not is_lawyer(db, target):
        raise DomainError("仅持证执业律师可被授予终审权（SPEC 铁律⑤）", code="APPROVE_NOT_LAWYER")

    existing = db.execute(
        select(CaseMember).where(CaseMember.case_id == case_id, CaseMember.user_id == body.user_id)
    ).scalar_one_or_none()
    if existing:
        existing.role_in_case = body.role_in_case
        existing.can_read = body.can_read
        existing.can_write = body.can_write
        existing.can_approve = body.can_approve
        member = existing
    else:
        member = CaseMember(
            case_id=case_id,
            user_id=body.user_id,
            role_in_case=body.role_in_case,
            can_read=body.can_read,
            can_write=body.can_write,
            can_approve=body.can_approve,
        )
        db.add(member)
    db.flush()
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="CASE_ASSIGN",
        resource_type="case",
        resource_id=case_id,
        detail={
            "target_user": body.user_id,
            "role_in_case": body.role_in_case,
            "can_read": body.can_read,
            "can_write": body.can_write,
            "can_approve": body.can_approve,
        },
    )
    db.commit()
    return {"message": "成员已更新", "can_approve": bool(member.can_approve) and can_approve_case(db, target, case_id)}
