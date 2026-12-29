"""审计端点：查询/链完整性校验（监管核查）"""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.app.api.v1.deps import require_perms
from backend.app.audit.service import audit_stats, query_audit, verify_chain
from backend.app.db.session import get_db
from backend.app.models import User
from backend.app.schemas import AuditView

router = APIRouter(prefix="/audit", tags=["审计"])


@router.get("", summary="审计日志查询（脱敏后）")
def list_audit(
    actor_id: str | None = Query(None),
    action: str | None = Query(None),
    resource_id: str | None = Query(None),
    offset: int = 0,
    limit: int = 100,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("audit:read")),
):
    rows = query_audit(
        db, actor_id=actor_id, action=action, resource_id=resource_id, offset=offset, limit=min(limit, 500)
    )
    return {"items": [AuditView.model_validate(r) for r in rows]}


@router.get("/verify", summary="哈希链完整性校验（监管核查导出前置；after_id 用于锚定基线后增量校验）")
def verify(
    after_id: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("audit:read")),
):
    ok, verified, broken = verify_chain(db, after_id=after_id)
    return {"intact": ok, "verified": verified, "broken_ids": broken[:50], "after_id": after_id}


@router.get("/stats", summary="审计统计")
def stats(
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("audit:read")),
):
    return audit_stats(db)


def _sign_package(package: dict) -> tuple[str, str]:
    """对导出包做规范化 SHA256 + HMAC-SHA256 签名（离线可验签）"""
    from backend.app.core.config import get_settings

    canonical = json.dumps(package, sort_keys=True, ensure_ascii=False, default=str)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    sig = hmac.new(get_settings().secret_key.encode("utf-8"), digest.encode("utf-8"), hashlib.sha256).hexdigest()
    return digest, sig


@router.get("/export", summary="监管核查审计导出包（带哈希链校验与 HMAC 签名，SPEC SEC-06）")
def export_audit(
    limit: int = Query(5000, ge=1, le=20000),
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("audit:export")),
):
    ok, verified, broken = verify_chain(db)
    rows = query_audit(db, offset=0, limit=limit)
    package = {
        "exported_at": datetime.now(UTC).isoformat(),
        "chain_intact": ok,
        "verified_records": verified,
        "broken_ids": broken[:50],
        "count": len(rows),
        "records": [AuditView.model_validate(r).model_dump(mode="json") for r in rows],
    }
    digest, signature = _sign_package(package)
    return {
        **package,
        "package_sha256": digest,
        "signature_algorithm": "HMAC-SHA256",
        "signature": signature,
    }


class ExportVerifyRequest(BaseModel):
    package: dict
    package_sha256: str
    signature: str


@router.post("/export/verify", summary="离线验签审计导出包")
def verify_export(
    body: ExportVerifyRequest,
    user: User = Depends(require_perms("audit:read")),
):
    digest, expected = _sign_package(body.package)
    return {
        "valid": hmac.compare_digest(digest, body.package_sha256) and hmac.compare_digest(expected, body.signature),
        "recomputed_sha256": digest,
    }
