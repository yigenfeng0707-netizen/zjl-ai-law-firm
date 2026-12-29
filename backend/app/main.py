"""
FastAPI 主入口（SPEC 1.4.1）

中间件链：请求追踪 → 认证解析 → 限流 → 防重放 → 业务 → 审计写入 → 免责声明盖章
"""

from __future__ import annotations

from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

from backend.app.api.v1 import (
    admin,
    audit,
    auth,
    cases,
    crm,
    digital_staff,
    doc_workbench,
    documents,
    esign,
    evidence,
    health,
    kb_admin,
    notifications,
    observability,
    ocr,
    payment,
    portal,
    privacy,
    tenants,
    workbench,
)
from backend.app.core.config import get_settings
from backend.app.middleware import RequestContextMiddleware
from backend.app.observability.logs import configure_logging
from backend.app.observability.tracing import instrument_fastapi, setup_tracing

configure_logging()

logger = structlog.get_logger()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logger.info("app_starting", app=settings.app_name, env=settings.env)
    # 内置 RBAC 数据种子（幂等）
    try:
        from backend.app.db.session import get_session_sync
        from backend.app.rbac.service import seed_rbac

        db = get_session_sync()
        try:
            seed_rbac(db)
            from backend.app.tenant.service import ensure_default_tenant

            ensure_default_tenant(db)
        finally:
            db.close()
        logger.info("rbac_seeded")
    except Exception as e:  # 开发期 DB 未就绪不致命
        logger.warning("rbac_seed_skipped", reason=str(e)[:200])
    yield
    logger.info("app_stopped")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=f"{settings.app_name} API",
        description="生产级全自动AI法律服务平台（SPEC V1.0 唯一开发基准）",
        version="0.1.0",
        docs_url="/docs" if not settings.is_production else None,
        redoc_url="/redoc" if not settings.is_production else None,
        lifespan=lifespan,
    )

    app.add_middleware(GZipMiddleware)
    # CORS 严格限制（SPEC 1.5）
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:3000", "http://localhost:5173"] if not settings.is_production else [],
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["*"],
    )
    app.add_middleware(RequestContextMiddleware)

    api_prefix = settings.api_prefix
    app.include_router(auth.router, prefix=api_prefix)
    app.include_router(cases.router, prefix=api_prefix)
    app.include_router(audit.router, prefix=api_prefix)
    app.include_router(health.router, prefix=api_prefix)
    app.include_router(workbench.router, prefix=api_prefix)
    app.include_router(crm.router, prefix=api_prefix)
    app.include_router(payment.router, prefix=api_prefix)
    app.include_router(esign.router, prefix=api_prefix)
    app.include_router(ocr.router, prefix=api_prefix)
    app.include_router(admin.router, prefix=api_prefix)
    app.include_router(documents.router, prefix=api_prefix)
    app.include_router(privacy.router, prefix=api_prefix)
    app.include_router(kb_admin.router, prefix=api_prefix)
    app.include_router(digital_staff.router, prefix=api_prefix)
    app.include_router(notifications.router, prefix=api_prefix)
    app.include_router(doc_workbench.router, prefix=api_prefix)
    app.include_router(observability.router, prefix=api_prefix)
    app.include_router(evidence.router, prefix=api_prefix)
    app.include_router(portal.router, prefix=api_prefix)
    app.include_router(tenants.router, prefix=api_prefix)

    # OpenTelemetry（R3-06 OBS-01）
    setup_tracing(settings)
    instrument_fastapi(app)

    # ---- 全局异常映射（领域错误 → 正确 HTTP 状态）----
    from fastapi import HTTPException
    from fastapi import Request as _Req
    from fastapi.responses import JSONResponse as _JSON

    from backend.app.core.utils import AuthError, DomainError, PermissionDeniedError

    @app.exception_handler(AuthError)
    async def _auth_err(_: _Req, exc: AuthError):
        return _JSON(status_code=401, content={"code": exc.code, "message": exc.message})

    @app.exception_handler(PermissionDeniedError)
    async def _perm_err(_: _Req, exc: PermissionDeniedError):
        return _JSON(status_code=403, content={"code": exc.code, "message": exc.message})

    @app.exception_handler(DomainError)
    async def _domain_err(_: _Req, exc: DomainError):
        status = 400
        if exc.code in ("RATE_LIMITED",):
            status = 429
        elif exc.code in ("REPLAY_DETECTED", "MISSING_NONCE", "CSRF_MISSING", "CSRF_INVALID"):
            status = 400
        elif exc.code in ("TOKEN_INVALID", "TOKEN_REVOKED", "TOKEN_TYPE_MISMATCH"):
            status = 401
        elif exc.code in (
            "CASE_NOT_FOUND",
            "CLIENT_NOT_FOUND",
            "USER_UNAVAILABLE",
            "TICKET_NOT_FOUND",
            "FOLLOWUP_NOT_FOUND",
        ):
            status = 404
        elif exc.code in (
            "WORKSPACE_NOT_FOUND",
            "TENANT_NOT_FOUND",
            "VERSION_NOT_FOUND",
            "NOTIFICATION_NOT_FOUND",
            "EMAIL_DELIVERY_NOT_FOUND",
            "ANNOTATION_NOT_FOUND",
            "SUGGESTION_NOT_FOUND",
            "DOC_NOT_FOUND",
            "EVIDENCE_NOT_FOUND",
            "PORTAL_CASE_NOT_FOUND",
            "PORTAL_DOC_NOT_FOUND",
        ):
            status = 404
        elif exc.code in (
            "VERSION_CONFLICT",
            "ANCHOR_STALE",
            "SUGGESTION_ALREADY_DECIDED",
            "EVIDENCE_RETRY_STATE_INVALID",
            "TENANT_EXISTS",
            "FINAL_HASH_MISMATCH",
        ):
            status = 409
        elif exc.code in (
            "TENANT_SUSPENDED",
            "TENANT_FORBIDDEN",
            "TENANT_QUOTA_EXCEEDED",
            "OBJECT_TENANT_MISMATCH",
        ):
            status = 403
        return _JSON(status_code=status, content={"code": exc.code, "message": exc.message})

    @app.exception_handler(HTTPException)
    async def _http_err(_: _Req, exc: HTTPException):
        return _JSON(status_code=exc.status_code, content={"code": "HTTP_ERROR", "message": str(exc.detail)})

    from pathlib import Path

    from fastapi.responses import FileResponse

    spa_dir = Path(settings.web_dist_dir).resolve() if settings.web_dist_dir else None
    spa_index = spa_dir / "index.html" if spa_dir else None
    spa_enabled = bool(spa_index is not None and spa_index.is_file())

    @app.get("/", include_in_schema=False)
    def root():
        if spa_enabled and spa_index is not None:
            return FileResponse(spa_index)
        return {
            "app": settings.app_name,
            "spec": "SPEC V1.0",
            "docs": "/docs" if not settings.is_production else None,
            "disclaimer": "【AI辅助生成，仅供内部参考，无法律效力，需执业律师终审确认】",
        }

    if spa_enabled and spa_dir is not None and spa_index is not None:

        @app.get("/{full_path:path}", include_in_schema=False)
        def spa_fallback(full_path: str):
            if full_path == "api" or full_path.startswith("api/"):
                return _JSON(status_code=404, content={"code": "HTTP_ERROR", "message": "Not Found"})
            target = (spa_dir / full_path).resolve()
            if full_path and target.is_relative_to(spa_dir) and target.is_file():
                return FileResponse(target)
            return FileResponse(spa_index)

    return app


app = create_app()
