"""租户主数据与配置覆盖服务（R4-01 / SPEC SEC-05、SCALE-01）"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.core.config import get_settings
from backend.app.core.utils import DomainError
from backend.app.models import Case, CaseDocument, LlmUsageRecord, RoleEnum, Tenant, User
from backend.app.tenant.context import DEFAULT_TENANT_ID, validate_tenant_id

_MODEL_OVERRIDE_KEYS = frozenset({"llm_api_base", "llm_low_model", "llm_mid_model", "llm_high_model"})
_PAYMENT_KEYS = frozenset({"alipay_sandbox", "mock_enabled"})
_DEFAULT_KNOWLEDGE_MODULES = ("ontology", "law", "precedent", "template", "risk_rule", "rag")


@dataclass(frozen=True)
class TenantSnapshot:
    id: str
    name: str
    status: str
    max_cases: int
    max_users: int
    config_json: str | None


_TENANT_CACHE: dict[str, tuple[float, TenantSnapshot]] = {}
_TENANT_CACHE_TTL = 10.0


def _snapshot(t: Tenant) -> TenantSnapshot:
    return TenantSnapshot(
        id=t.id,
        name=t.name,
        status=t.status,
        max_cases=t.max_cases or 0,
        max_users=t.max_users or 0,
        config_json=t.config_json,
    )


def get_tenant_cached(db: Session, tenant_id: str) -> TenantSnapshot | None:
    tid = validate_tenant_id(tenant_id)
    now = time.monotonic()
    hit = _TENANT_CACHE.get(tid)
    if hit and now - hit[0] < _TENANT_CACHE_TTL:
        return hit[1]
    t = db.get(Tenant, tid)
    if t is None:
        _TENANT_CACHE.pop(tid, None)
        return None
    snap = _snapshot(t)
    _TENANT_CACHE[tid] = (now, snap)
    return snap


def invalidate_tenant_cache(tenant_id: str | None = None) -> None:
    if tenant_id is None:
        _TENANT_CACHE.clear()
    else:
        _TENANT_CACHE.pop(tenant_id, None)


def ensure_default_tenant(db: Session) -> Tenant:
    t = db.get(Tenant, DEFAULT_TENANT_ID)
    if t is None:
        t = Tenant(id=DEFAULT_TENANT_ID, name="默认律所", status="active", max_cases=0, max_users=0)
        db.add(t)
        db.commit()
    return t


def _check_str(val: Any, field: str, max_len: int) -> None:
    if not isinstance(val, str) or not val.strip() or len(val) > max_len:
        raise DomainError(f"配置项 {field} 须为长度 1-{max_len} 的字符串", code="INVALID_TENANT_CONFIG")


def validate_tenant_config(cfg: dict | None) -> dict:
    """校验租户级配置覆盖；禁止覆盖模型密钥/私钥等敏感字段"""
    if cfg is None:
        return {}
    if not isinstance(cfg, dict):
        raise DomainError("租户配置必须为 JSON 对象", code="INVALID_TENANT_CONFIG")
    allowed_top = {
        "brand_name",
        "seal_org_name",
        "seal_no",
        "knowledge_modules",
        "model_overrides",
        "payment",
        "role_labels",
    }
    unknown = set(cfg.keys()) - allowed_top
    if unknown:
        raise DomainError(f"不支持的租户配置键：{sorted(unknown)}", code="INVALID_TENANT_CONFIG")

    clean: dict[str, Any] = {}
    for k in ("brand_name", "seal_org_name", "seal_no"):
        if k in cfg:
            _check_str(cfg[k], k, 128 if k != "seal_no" else 64)
            clean[k] = cfg[k]

    if "knowledge_modules" in cfg:
        km = cfg["knowledge_modules"]
        if not isinstance(km, dict):
            raise DomainError("knowledge_modules 必须为对象", code="INVALID_TENANT_CONFIG")
        for mk, mv in km.items():
            if not isinstance(mk, str) or not mk or len(mk) > 32 or not isinstance(mv, bool):
                raise DomainError("knowledge_modules 键须为模块名、值为布尔值", code="INVALID_TENANT_CONFIG")
        clean["knowledge_modules"] = dict(km)

    if "model_overrides" in cfg:
        mo = cfg["model_overrides"]
        if not isinstance(mo, dict):
            raise DomainError("model_overrides 必须为对象", code="INVALID_TENANT_CONFIG")
        bad = set(mo.keys()) - _MODEL_OVERRIDE_KEYS
        if bad:
            raise DomainError(
                f"模型覆盖不允许修改键（禁止密钥/非端点字段）：{sorted(bad)}", code="INVALID_TENANT_CONFIG"
            )
        for mk, mv in mo.items():
            if not isinstance(mv, str) or len(mv) > 200 or (not mv.strip() and mk != "llm_api_base"):
                raise DomainError(f"模型覆盖项 {mk} 值非法", code="INVALID_TENANT_CONFIG")
        clean["model_overrides"] = dict(mo)

    if "payment" in cfg:
        pm = cfg["payment"]
        if not isinstance(pm, dict) or (set(pm.keys()) - _PAYMENT_KEYS):
            raise DomainError(f"payment 配置仅允许 {sorted(_PAYMENT_KEYS)}", code="INVALID_TENANT_CONFIG")
        for pk, pv in pm.items():
            if not isinstance(pv, bool):
                raise DomainError(f"payment.{pk} 必须为布尔值", code="INVALID_TENANT_CONFIG")
        clean["payment"] = dict(pm)

    if "role_labels" in cfg:
        rl = cfg["role_labels"]
        if not isinstance(rl, dict):
            raise DomainError("role_labels 必须为对象", code="INVALID_TENANT_CONFIG")
        valid_roles = {r.value for r in RoleEnum}
        for rk, rv in rl.items():
            if rk not in valid_roles:
                raise DomainError(f"未知角色代码：{rk}", code="INVALID_TENANT_CONFIG")
            _check_str(rv, f"role_labels.{rk}", 32)
        clean["role_labels"] = dict(rl)

    return clean


def load_overrides(tenant: Tenant | TenantSnapshot | None) -> dict:
    if tenant is None or not tenant.config_json:
        return {}
    try:
        raw = json.loads(tenant.config_json)
    except (ValueError, TypeError):
        return {}
    return validate_tenant_config(raw)


def get_effective_config(tenant: Tenant | TenantSnapshot | None) -> dict:
    s = get_settings()
    eff: dict[str, Any] = {
        "brand_name": s.app_name,
        "seal_org_name": s.seal_org_name,
        "seal_no": s.seal_no,
        "knowledge_modules": {m: True for m in _DEFAULT_KNOWLEDGE_MODULES},
        "model_overrides": {
            "llm_api_base": s.llm_api_base,
            "llm_low_model": s.llm_low_model,
            "llm_mid_model": s.llm_mid_model,
            "llm_high_model": s.llm_high_model,
        },
        "payment": {
            "alipay_sandbox": s.alipay_sandbox,
            "mock_enabled": not bool(s.alipay_app_id),
        },
        "role_labels": {},
    }
    overrides = load_overrides(tenant)
    for k, v in overrides.items():
        if isinstance(v, dict) and isinstance(eff.get(k), dict):
            eff[k] = {**eff[k], **v}
        else:
            eff[k] = v
    return eff


def get_tenant_usage(db: Session, tenant_id: str) -> dict:
    tid = validate_tenant_id(tenant_id)
    tenant = db.get(Tenant, tid)
    if tenant is None:
        raise DomainError("租户不存在", code="TENANT_NOT_FOUND")

    def _scalar(stmt):
        return db.execute(stmt.execution_options(skip_tenant_filter=True)).scalar() or 0

    users = _scalar(select(func.count(User.id)).where(User.tenant_id == tid))
    cases_total = _scalar(select(func.count(Case.id)).where(Case.tenant_id == tid))
    cases_active = _scalar(select(func.count(Case.id)).where(Case.tenant_id == tid, Case.status != "archived"))
    doc_count = _scalar(select(func.count(CaseDocument.id)).where(CaseDocument.tenant_id == tid))
    storage_bytes = _scalar(
        select(func.coalesce(func.sum(CaseDocument.size_bytes), 0)).where(CaseDocument.tenant_id == tid)
    )

    month_start = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    llm_cost_month = _scalar(
        select(func.coalesce(func.sum(LlmUsageRecord.cost_cny), 0)).where(
            LlmUsageRecord.tenant_id == tid,
            LlmUsageRecord.created_at >= month_start,
        )
    )
    llm_calls_month = _scalar(
        select(func.count(LlmUsageRecord.id)).where(
            LlmUsageRecord.tenant_id == tid,
            LlmUsageRecord.created_at >= month_start,
        )
    )
    return {
        "tenant_id": tid,
        "status": tenant.status,
        "quota": {"max_cases": tenant.max_cases or 0, "max_users": tenant.max_users or 0},
        "usage": {
            "users": int(users),
            "cases_total": int(cases_total),
            "cases_active": int(cases_active),
            "documents": int(doc_count),
            "storage_bytes": int(storage_bytes),
            "llm_cost_cny_month": float(llm_cost_month),
            "llm_calls_month": int(llm_calls_month),
        },
    }


def tenant_view(tenant: Tenant | TenantSnapshot, db: Session | None = None) -> dict:
    data = {
        "tenant_id": tenant.id,
        "name": tenant.name,
        "status": tenant.status,
        "max_cases": tenant.max_cases,
        "max_users": tenant.max_users,
        "overrides": load_overrides(tenant),
        "effective_config": get_effective_config(tenant),
    }
    if db is not None:
        data["usage"] = get_tenant_usage(db, tenant.id)["usage"]
    return data
