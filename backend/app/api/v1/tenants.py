"""租户管理后台 API（R4-01 / SPEC SCALE-01）：创建/停用/配额/用量/租户级配置覆盖"""

from __future__ import annotations

import json
import secrets

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.app.api.v1.deps import get_current_user
from backend.app.audit.service import write_audit
from backend.app.core.utils import DomainError, PermissionDeniedError
from backend.app.crypto.service import encrypt_field
from backend.app.db.session import get_db
from backend.app.models import Role, Tenant, User, UserRole
from backend.app.security.jwt_service import load_user_roles
from backend.app.security.login_service import hash_password
from backend.app.tenant.context import get_current_tenant_id, tenant_context, validate_tenant_id
from backend.app.tenant.service import (
    ensure_default_tenant,
    get_tenant_usage,
    invalidate_tenant_cache,
    load_overrides,
    tenant_view,
    validate_tenant_config,
)

router = APIRouter(prefix="/tenants", tags=["租户管理"])


class TenantAdminInit(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=8, max_length=128)
    email: str = Field(min_length=5, max_length=128)


class TenantCreateRequest(BaseModel):
    tenant_id: str | None = None
    name: str = Field(min_length=1, max_length=128)
    config: dict | None = None
    max_cases: int = Field(default=0, ge=0)
    max_users: int = Field(default=0, ge=0)
    admin: TenantAdminInit | None = None


class TenantPatchRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    status: str | None = None
    config: dict | None = None
    max_cases: int | None = Field(default=None, ge=0)
    max_users: int | None = Field(default=None, ge=0)


def _is_super_admin(db: Session, user: User) -> bool:
    return "super_admin" in load_user_roles(db, user.id)


def _require_super_admin(db: Session, user: User) -> None:
    if not _is_super_admin(db, user):
        raise PermissionDeniedError("仅平台超级管理员可管理租户")


def _require_tenant_view_access(db: Session, user: User, tenant_id: str) -> None:
    if _is_super_admin(db, user):
        return
    roles = set(load_user_roles(db, user.id))
    if tenant_id == get_current_tenant_id() and ("admin" in roles or "managing_partner" in roles):
        return
    raise PermissionDeniedError("无权查看其他租户信息")


@router.post("", summary="创建租户（平台超管；可同步初始化租户管理员）")
def create_tenant(
    body: TenantCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _require_super_admin(db, user)
    tid = validate_tenant_id(body.tenant_id) if body.tenant_id else f"tnt_{secrets.token_hex(4)}"
    if db.get(Tenant, tid) is not None:
        raise DomainError("租户已存在", code="TENANT_EXISTS")

    clean_cfg = validate_tenant_config(body.config)
    init_admin: User | None = None
    if body.admin is not None:
        dup = db.execute(
            select(User)
            .where(or_(User.username == body.admin.username, User.email == body.admin.email))
            .execution_options(skip_tenant_filter=True)
        ).first()
        if dup is not None:
            raise DomainError("初始管理员用户名或邮箱已存在", code="USERNAME_TAKEN")
        init_admin = User(
            username=body.admin.username,
            email=body.admin.email,
            password_hash=hash_password(body.admin.password),
            real_name_encrypted=encrypt_field(body.admin.username),
            is_active=True,
        )

    tenant = Tenant(
        id=tid,
        name=body.name,
        status="active",
        max_cases=body.max_cases,
        max_users=body.max_users,
        config_json=json.dumps(clean_cfg, ensure_ascii=False) if clean_cfg else None,
    )
    db.add(tenant)
    db.flush()

    if init_admin is not None:
        with tenant_context(tid):
            db.add(init_admin)
            db.flush()
            role = db.execute(select(Role).where(Role.code == "admin")).scalar_one_or_none()
            if role is not None:
                db.add(UserRole(user_id=init_admin.id, role_id=role.id))
            write_audit(
                db,
                trace_id=request.state.trace_id,
                actor_id=user.id,
                action="TENANT_CREATE",
                resource_type="tenant",
                resource_id=tid,
                detail={"name": body.name, "initial_admin_id": init_admin.id},
            )
    else:
        write_audit(
            db,
            trace_id=request.state.trace_id,
            actor_id=user.id,
            action="TENANT_CREATE",
            resource_type="tenant",
            resource_id=tid,
            detail={"name": body.name},
        )
    db.commit()
    invalidate_tenant_cache(tid)
    return {"tenant": tenant_view(tenant), "admin_user_id": init_admin.id if init_admin else None}


@router.get("", summary="租户列表（平台超管）")
def list_tenants(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _require_super_admin(db, user)
    rows = db.execute(select(Tenant).order_by(Tenant.created_at.asc())).scalars().all()
    return {"items": [tenant_view(t, db) for t in rows]}


@router.get("/current", summary="当前会话生效租户与配置（品牌/签章/知识模块/支付）")
def current_tenant(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    tid = get_current_tenant_id()
    tenant = db.get(Tenant, tid)
    if tenant is None and tid == "default":
        tenant = ensure_default_tenant(db)
    if tenant is None:
        raise DomainError("当前租户不存在", code="TENANT_NOT_FOUND")
    acting = getattr(request.state, "tenant_id", tid)
    return {
        **tenant_view(tenant, db),
        "acting_tenant_id": acting,
        "impersonated": bool(getattr(request.state, "tenant_impersonated", False)),
    }


@router.get("/{tenant_id}/usage", summary="租户配额与用量明细")
def tenant_usage(
    tenant_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    validate_tenant_id(tenant_id)
    _require_tenant_view_access(db, user, tenant_id)
    return get_tenant_usage(db, tenant_id)


@router.get("/{tenant_id}", summary="租户详情与生效配置")
def get_tenant(
    tenant_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    validate_tenant_id(tenant_id)
    _require_tenant_view_access(db, user, tenant_id)
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise DomainError("租户不存在", code="TENANT_NOT_FOUND")
    return tenant_view(tenant, db)


@router.patch("/{tenant_id}", summary="更新租户名称/状态/配额/配置覆盖（平台超管）")
def patch_tenant(
    tenant_id: str,
    body: TenantPatchRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _require_super_admin(db, user)
    validate_tenant_id(tenant_id)
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise DomainError("租户不存在", code="TENANT_NOT_FOUND")

    changes: dict = {}
    if body.name is not None:
        tenant.name = body.name
        changes["name"] = body.name
    if body.status is not None:
        if body.status not in ("active", "suspended"):
            raise DomainError("租户状态仅允许 active 或 suspended", code="INVALID_TENANT_CONFIG")
        tenant.status = body.status
        changes["status"] = body.status
    if body.max_cases is not None:
        tenant.max_cases = body.max_cases
        changes["max_cases"] = body.max_cases
    if body.max_users is not None:
        tenant.max_users = body.max_users
        changes["max_users"] = body.max_users
    if body.config is not None:
        merged = load_overrides(tenant)
        for k, v in body.config.items():
            if v is None:
                merged.pop(k, None)
            elif isinstance(v, dict) and isinstance(merged.get(k), dict):
                merged[k] = {**merged[k], **v}
            else:
                merged[k] = v
        clean = validate_tenant_config(merged)
        tenant.config_json = json.dumps(clean, ensure_ascii=False) if clean else None
        changes["config_keys"] = sorted(body.config.keys())

    db.flush()
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="TENANT_UPDATE",
        resource_type="tenant",
        resource_id=tenant.id,
        detail=changes,
    )
    db.commit()
    invalidate_tenant_cache(tenant.id)
    return tenant_view(tenant, db)
