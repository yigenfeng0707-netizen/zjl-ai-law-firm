"""可观测与成本/漂移看板 API（R3-06 / R3-07）"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.v1.deps import require_perms
from backend.app.db.session import get_db
from backend.app.models import OpsAlertEvent, User
from backend.app.observability.cost import check_cost_budgets, get_cost_summary
from backend.app.observability.drift import compute_drift_report, run_drift_check
from backend.app.observability.logs import query_logs
from backend.app.observability.tracing import build_span_tree, query_spans

router = APIRouter(prefix="/observability", tags=["可观测与成本"])


@router.get("/trace/{trace_id}", summary="按业务 trace_id 查看完整 span 树与全链路日志")
def trace_detail(
    trace_id: str,
    _user: User = Depends(require_perms("audit:read")),
):
    spans = query_spans(trace_id)
    logs = query_logs(trace_id=trace_id, limit=200)
    return {
        "trace_id": trace_id,
        "span_count": len(spans),
        "spans": spans,
        "tree": build_span_tree(spans),
        "logs": logs,
    }


@router.get("/logs", summary="按 trace_id 检索结构化日志（已脱敏）")
def logs_by_trace(
    trace_id: str | None = None,
    limit: int = Query(100, ge=1, le=1000),
    _user: User = Depends(require_perms("audit:read")),
):
    items = query_logs(trace_id=trace_id, limit=limit)
    return {"items": items, "total": len(items)}


@router.get("/cost/summary", summary="成本看板（按模型/案件/租户/档位统计 token 与费用）")
def cost_summary(
    days: int = Query(30, ge=1, le=365),
    group_by: str = Query("model"),
    db: Session = Depends(get_db),
    _user: User = Depends(require_perms("audit:read")),
):
    return get_cost_summary(db, days=days, group_by=group_by)


@router.get("/cost/budgets", summary="成本预算检查（日/月预算与单案超阈，落告警）")
def cost_budgets(
    case_id: str | None = None,
    db: Session = Depends(get_db),
    _user: User = Depends(require_perms("audit:read")),
):
    return check_cost_budgets(db, case_id=case_id)


@router.get("/drift/report", summary="线上质量漂移报表（只读计算，不写告警）")
def drift_report(
    days: int = Query(1, ge=1, le=90),
    db: Session = Depends(get_db),
    _user: User = Depends(require_perms("audit:read")),
):
    return compute_drift_report(db, days=days)


@router.post("/drift/check", summary="执行漂移检查（超阈告警并可归档报告）")
def drift_check(
    days: int = Query(1, ge=1, le=90),
    archive: bool = False,
    db: Session = Depends(get_db),
    _user: User = Depends(require_perms("audit:read")),
):
    return run_drift_check(db, days=days, archive=archive)


@router.get("/alerts", summary="成本/预算/漂移告警事件列表")
def list_alerts(
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    _user: User = Depends(require_perms("audit:read")),
):
    rows = db.execute(select(OpsAlertEvent).order_by(OpsAlertEvent.created_at.desc()).limit(limit)).scalars().all()
    return {
        "items": [
            {
                "id": r.id,
                "kind": r.kind,
                "severity": r.severity,
                "metric_value": r.metric_value,
                "threshold": r.threshold,
                "message": r.message,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
    }
