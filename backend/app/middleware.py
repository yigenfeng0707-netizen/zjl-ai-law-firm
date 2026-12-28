"""
HTTP 中间件链（SPEC 1.4.2 全链路审计 + 1.5 防越权）

职责：
1. 请求追踪 ID（trace_id 贯穿日志/审计/LangGraph）
2. 认证解析（JWT → Principal，失败不阻断公开路由）
3. 限流 + 防重放（写请求强制 nonce）
4. 统一审计写入（含越权拦截记录，result=denied）
5. 所有 AI 来源响应加盖免责声明（铁律①）
"""

from __future__ import annotations

import time
import uuid

import structlog
from fastapi import Request, Response
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware

from backend.app.audit.service import write_audit
from backend.app.core.utils import DomainError, gen_id
from backend.app.crypto.service import desensitize
from backend.app.security.jwt_service import decode_token, principal_from_payload
from backend.app.security.principal import Principal
from backend.app.security.request_guard import check_rate_limit, check_replay, verify_csrf_token

logger = structlog.get_logger()

PUBLIC_PATHS = (
    "/api/v1/health",
    "/api/v1/auth/login",
    "/api/v1/auth/register",
    "/api/v1/auth/refresh",
    "/api/v1/auth/logout",
    "/docs",
    "/openapi.json",
    "/redoc",
    "/metrics",
)


class RequestContextMiddleware(BaseHTTPMiddleware):
    """注入 trace_id、解析 Principal、限流、防重放、审计"""

    async def dispatch(self, request: Request, call_next):
        start = time.perf_counter()
        trace_id = request.headers.get("X-Trace-Id") or gen_id("trc_")
        request.state.trace_id = trace_id
        from backend.app.observability.context import current_trace_id

        current_trace_id.set(trace_id)

        method = request.method
        path = request.url.path
        is_public = any(path.startswith(p) for p in PUBLIC_PATHS)

        # ---- 认证解析（不强制；端点级依赖再校验）----
        # 浏览器优先 httpOnly Cookie；API 客户端仍兼容 Authorization: Bearer
        principal: Principal | None = None
        payload: dict | None = None
        auth_from_cookie = False
        auth = request.headers.get("Authorization", "")
        token_value = auth[7:] if auth.startswith("Bearer ") else request.cookies.get("zjl_access_token")
        if token_value:
            try:
                payload = decode_token(token_value)
                principal = principal_from_payload(payload)
                auth_from_cookie = not auth.startswith("Bearer ")
            except Exception:
                principal = None  # 无效令牌交由端点处理 401
        request.state.principal = principal

        # ---- 租户解析（R4-01）：JWT tid 归属租户；超管可通过 X-Tenant-Id 显式切换 ----
        from backend.app.tenant.context import DEFAULT_TENANT_ID, tenant_context, validate_tenant_id

        acting_tid = DEFAULT_TENANT_ID
        impersonated = False
        if principal:
            acting_tid = principal.tenant_id or DEFAULT_TENANT_ID
            if not payload or "tid" not in payload:
                # 旧版无 tid 令牌无感升级：回查账号归属租户
                home = _lookup_user_tenant(principal.user_id)
                if home:
                    acting_tid = home
                    principal.tenant_id = home
            req_tid = (request.headers.get("X-Tenant-Id") or "").strip()
            try:
                if req_tid:
                    validate_tenant_id(req_tid)
                if req_tid and req_tid != acting_tid:
                    if "super_admin" not in principal.roles:
                        _audit(request, principal, "TENANT_FORBIDDEN", result="denied", detail={"target": req_tid})
                        return _error(403, DomainError("非平台超管禁止切换租户", code="TENANT_FORBIDDEN"))
                    target = await run_in_threadpool(_safe_tenant_snapshot, req_tid)
                    if target is None:
                        return _error(404, DomainError("目标租户不存在", code="TENANT_NOT_FOUND"))
                    if target.status != "active":
                        return _error(403, DomainError("目标租户已停用", code="TENANT_SUSPENDED"))
                    acting_tid = req_tid
                    impersonated = True
                    principal.tenant_id = req_tid
                else:
                    snap = await run_in_threadpool(_safe_tenant_snapshot, acting_tid)
                    if snap is not None and snap.status != "active" and "super_admin" not in principal.roles:
                        _audit(
                            request, principal, "TENANT_SUSPENDED", result="denied", detail={"tenant_id": acting_tid}
                        )
                        return _error(403, DomainError("租户已停用，请联系平台管理员", code="TENANT_SUSPENDED"))
            except Exception as e:
                from backend.app.core.utils import DomainError as _DE

                if isinstance(e, _DE):
                    return _error(400, e)
                logger.warning("tenant_resolve_error", error=str(e)[:200])
        request.state.tenant_id = acting_tid
        request.state.tenant_impersonated = impersonated

        client_ip = _client_ip(request)

        # ---- 安全前置：限流（未登录按 IP 计）----
        rl_key = f"{principal.user_id}" if principal else f"ip:{client_ip}"
        try:
            await run_in_threadpool(check_rate_limit, rl_key)
        except Exception as e:
            await run_in_threadpool(_audit, request, None, "RATE_LIMITED", result="denied", detail={"key": rl_key})
            return _error(429, e)

        # ---- 防重放：非公开写请求必须带 nonce----
        if not is_public and method in ("POST", "PUT", "PATCH", "DELETE"):
            try:
                await run_in_threadpool(check_replay, request.headers.get("X-Request-Nonce"))
            except Exception as e:
                await run_in_threadpool(
                    _audit, request, principal, "REPLAY_BLOCKED", result="denied", detail={"path": path}
                )
                return _error(400, e)

        # ---- CSRF：Cookie 会话下的非公开写请求必须回传同源 CSRF token ----
        if principal and auth_from_cookie and not is_public and method in ("POST", "PUT", "PATCH", "DELETE"):
            try:
                await run_in_threadpool(verify_csrf_token, principal.user_id, request.headers.get("X-CSRF-Token"))
            except Exception as e:
                await run_in_threadpool(
                    _audit, request, principal, "CSRF_BLOCKED", result="denied", detail={"path": path}
                )
                return _error(400, e)

        # ---- 执行（全程绑定当前租户 ContextVar，响应尾部审计同样归属该租户）----
        with tenant_context(acting_tid):
            try:
                response: Response = await call_next(request)
            except Exception as exc:
                duration_ms = (time.perf_counter() - start) * 1000
                logger.exception("request_error", trace_id=trace_id, path=path, duration_ms=duration_ms)
                await run_in_threadpool(
                    _audit,
                    request,
                    principal,
                    "REQUEST_ERROR",
                    result="error",
                    detail={"path": path, "error": str(exc)[:500]},
                )
                raise

            duration_ms = (time.perf_counter() - start) * 1000
            response.headers["X-Trace-Id"] = trace_id
            response.headers["X-Tenant-Id"] = acting_tid
            response.headers["X-Response-Time-ms"] = f"{duration_ms:.1f}"
            # 隐式 AI 生成内容标识（《人工智能生成合成内容标识办法》）：机器可读响应头
            response.headers["X-AI-Generated"] = "true"
            response.headers["X-AI-Generated-By"] = "zjl-law-ai-platform"

            # Prometheus 指标（SPEC 1.7）
            try:
                from backend.app.metrics import HTTP_LATENCY, HTTP_REQUESTS

                route = request.scope.get("route")
                path_tpl = getattr(route, "path", path)  # 归一化路径参数，防基数爆炸
                HTTP_REQUESTS.labels(method, path_tpl, str(response.status_code)).inc()
                HTTP_LATENCY.labels(method, path_tpl).observe(duration_ms / 1000)
            except Exception:  # noqa: BLE001, S110 指标失败不影响业务
                pass

            # 普通成功请求的审计（避免噪声：仅非公开路径）
            if not is_public:
                await run_in_threadpool(
                    _audit,
                    request,
                    principal,
                    f"{method} {path}",
                    result="success" if response.status_code < 400 else "denied",
                    detail={"status": response.status_code, "ms": round(duration_ms, 1), "tenant_id": acting_tid},
                )
            log_fn = logger.error if response.status_code >= 500 else logger.info
            log_fn(
                "request_done",
                trace_id=trace_id,
                method=method,
                path=path,
                status=response.status_code,
                tenant_id=acting_tid,
                duration_ms=round(duration_ms, 1),
            )
            return response


def _audit(request: Request, principal: Principal | None, action: str, *, result: str, detail: dict | None) -> None:
    """尽量写入审计；DB 不可用时降级为日志，不得阻断主流程"""
    try:
        from backend.app.db.session import get_session_sync

        db = get_session_sync()
        try:
            write_audit(
                db,
                trace_id=request.state.trace_id,
                actor_id=principal.user_id if principal else None,
                actor_role=(principal.roles[0] if principal and principal.roles else None),
                action=action,
                resource_type=None,
                resource_id=None,
                ip=_client_ip(request),
                user_agent=request.headers.get("User-Agent", "")[:255],
                request_path=request.url.path,
                request_method=request.method,
                result=result,
                detail=detail,
            )
            db.commit()
        finally:
            db.close()
    except Exception as exc:
        logger.warning(
            "audit_write_failed",
            action=action,
            error=f"{type(exc).__name__}: {str(exc)[:200]}",
            detail=desensitize(str(detail)),
        )


def _lookup_user_tenant(user_id: str) -> str | None:
    try:
        from backend.app.db.session import get_session_sync
        from backend.app.models import User

        db = get_session_sync()
        try:
            u = db.get(User, user_id, execution_options={"skip_tenant_filter": True})
            return u.tenant_id if u else None
        finally:
            db.close()
    except Exception:  # noqa: BLE001
        return None


def _safe_tenant_snapshot(tenant_id: str):
    try:
        from backend.app.db.session import get_session_sync

        db = get_session_sync()
        try:
            from backend.app.tenant.service import get_tenant_cached

            return get_tenant_cached(db, tenant_id)
        finally:
            db.close()
    except Exception:  # noqa: BLE001 DB 抖动时不阻断请求，交由下游依赖处理
        return None


def _client_ip(request: Request) -> str:
    fwd = request.headers.get("X-Forwarded-For", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _error(status: int, exc: Exception) -> JSONResponse:
    from backend.app.core.utils import DomainError

    code = exc.code if isinstance(exc, DomainError) else "ERROR"
    return JSONResponse(
        status_code=status,
        content={"code": code, "message": str(exc), "trace_id": uuid.uuid4().hex},
    )
