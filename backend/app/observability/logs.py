"""结构化日志（OBS-03）：自动注入 trace_id / OTel trace_id、敏感字段递归脱敏、可选轮转文件、按 trace_id 检索"""

from __future__ import annotations

import logging
import logging.handlers
import threading
from collections import deque
from typing import Any

import structlog
from opentelemetry import trace

from backend.app.crypto.service import sanitize_for_log

_SENSITIVE_KEY_PARTS = ("password", "secret", "token", "api_key", "apikey", "authorization", "private_key", "csrf")

_BUFFER: deque[dict[str, Any]] = deque(maxlen=3000)
_LOCK = threading.Lock()


def _redact_value(key: str, value: Any) -> Any:
    kl = key.lower()
    if any(part in kl for part in _SENSITIVE_KEY_PARTS) and isinstance(value, str):
        return "***REDACTED***"
    if isinstance(value, str):
        # 不记录超长正文（案卷正文按要求脱敏/截断），最多保留 500 字符
        cleaned = sanitize_for_log(value) or ""
        return cleaned if len(cleaned) <= 500 else cleaned[:500] + "…[truncated]"
    return sanitize_for_log(value)


def enrich_redact_and_capture(logger: Any, method_name: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    from backend.app.observability.context import current_case_id, current_trace_id

    tid = current_trace_id.get()
    if tid and "trace_id" not in event_dict:
        event_dict["trace_id"] = tid
    cid = current_case_id.get()
    if cid and "case_id" not in event_dict:
        event_dict["case_id"] = cid

    span_ctx = trace.get_current_span().get_span_context()
    if span_ctx and span_ctx.is_valid:
        event_dict.setdefault("otel_trace_id", format(span_ctx.trace_id, "032x"))
        event_dict.setdefault("span_id", format(span_ctx.span_id, "016x"))

    clean = {k: _redact_value(str(k), v) for k, v in event_dict.items()}
    with _LOCK:
        _BUFFER.append(dict(clean))
    return clean


_FILE_HANDLER: logging.handlers.RotatingFileHandler | None = None
_FILE_LOCK = threading.Lock()


class _RotatingFileWriter:
    """在 JSONRenderer 之后把单行 JSON 同步写入 RotatingFileHandler，不改变返回给 PrintLogger 的字符串"""

    def __call__(self, logger: Any, method_name: str, event_dict: Any) -> Any:
        with _FILE_LOCK:
            fh = _FILE_HANDLER
        if fh is not None and isinstance(event_dict, str):
            record = logging.LogRecord("zjl.structlog", logging.INFO, "", 0, event_dict, None, None)
            fh.emit(record)
        return event_dict


def _setup_file_handler(settings) -> None:
    global _FILE_HANDLER
    if not settings.log_file_enabled:
        return
    import os

    with _FILE_LOCK:
        if _FILE_HANDLER is not None:
            return
        os.makedirs(settings.log_dir, exist_ok=True)
        path = os.path.join(settings.log_dir, "app.log")
        fh = logging.handlers.RotatingFileHandler(path, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(message)s"))
        _FILE_HANDLER = fh


def configure_logging(settings=None) -> None:
    """幂等配置 structlog：业务 trace_id + OTel trace_id 注入 + 脱敏 + 内存环形缓冲 + 可选轮转文件"""
    from backend.app.core.config import get_settings

    s = settings or get_settings()
    _setup_file_handler(s)
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            enrich_redact_and_capture,
            structlog.processors.JSONRenderer(ensure_ascii=False),
            _RotatingFileWriter(),
        ],
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=False,
    )


def query_logs(*, trace_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    """按业务 trace_id 检索全链路日志（无 trace_id 时返回最近日志；已脱敏）"""
    limit = max(1, min(limit, 1000))
    with _LOCK:
        rows = list(_BUFFER)
    if trace_id:
        rows = [r for r in rows if r.get("trace_id") == trace_id]
    return list(reversed(rows))[:limit]
