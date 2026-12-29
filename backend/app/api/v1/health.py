"""健康检查 + Prometheus 指标端点（SPEC 1.7）"""

from __future__ import annotations

import os
import time

from fastapi import APIRouter, Depends
from prometheus_client import Counter, Histogram
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.core.config import get_settings
from backend.app.db.session import get_db

router = APIRouter(tags=["运维"])

# 监控指标（SPEC 1.7：QPS、延迟、错误率、门禁通过率）
http_requests_total = Counter("http_requests_total", "HTTP 请求总数", ["method", "path", "status"])
http_request_duration = Histogram("http_request_duration_seconds", "HTTP 请求耗时", ["method", "path"])
qa_gate_total = Counter("qa_gate_total", "质量门禁校验次数", ["result"])
model_cost_yuan = Counter("model_cost_yuan_total", "模型调用成本（元）", ["tier"])


@router.get("/health", summary="健康检查")
def health(db: Session = Depends(get_db)):
    checks: dict[str, str] = {}
    # DB
    try:
        db.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as e:
        checks["database"] = f"degraded: {e!s}"[:100]
    # Redis
    try:
        from backend.app.security.redis_client import get_redis

        get_redis().ping()
        checks["redis"] = "ok"
    except Exception as e:
        checks["redis"] = f"degraded: {e!s}"[:100]
    settings = get_settings()
    overall = "ok" if all(v == "ok" for v in checks.values()) else "degraded"
    return {
        "status": overall,
        "app": settings.app_name,
        "version": os.getenv("APP_VERSION", "0.1.0"),
        "env": settings.env,
        "checks": checks,
        "timestamp": int(time.time()),
    }


@router.get("/metrics", summary="Prometheus 指标")
def metrics():
    from fastapi import Response

    from backend.app.metrics import render_metrics

    content, content_type = render_metrics()
    return Response(content=content, media_type=content_type)
