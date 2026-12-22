"""审计端点：查询/链完整性校验（监管核查）"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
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


@router.get("/verify", summary="哈希链完整性校验（监管核查导出前置）")
def verify(
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("audit:read")),
):
    ok, verified, broken = verify_chain(db)
    return {"intact": ok, "verified": verified, "broken_ids": broken[:50]}


@router.get("/stats", summary="审计统计")
def stats(
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("audit:read")),
):
    return audit_stats(db)
