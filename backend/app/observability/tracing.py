"""OpenTelemetry 接线（OBS-01）：FastAPI / httpx / Celery / LangGraph 节点 span，trace_id 贯穿与 span 树查询

设计：
- span 同时写入内存环形缓冲（供实时按 trace_id 查询）与本地 JSONL 文件（供持久留存/离线采集），不记录请求体/案卷正文；
- 若配置 OTEL_EXPORTER_OTLP_ENDPOINT，额外导出至 OTLP HTTP 采集器；
- 业务 trace_id（trc_...）写入每个 span 的 zjl.trace_id 属性与日志字段，实现业务 ID ↔ OTel span 树双向关联。
"""

from __future__ import annotations

import json
import os
import threading
from collections import deque
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter
from opentelemetry.trace import Status, StatusCode

from backend.app.crypto.service import sanitize_for_log

_SPANS: deque[dict[str, Any]] = deque(maxlen=10000)
_LOCK = threading.Lock()
_PROVIDER: TracerProvider | None = None
_GLOBAL_INSTRUMENTED = False

_SENSITIVE_ATTR_PARTS = ("prompt", "content", "body", "password", "token", "secret", "key", "text")


def _clean_attr(key: str, value: Any) -> Any:
    if any(p in key.lower() for p in _SENSITIVE_ATTR_PARTS):
        return "***REDACTED***"
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    text = str(sanitize_for_log(str(value)) or "")
    return text[:200]


def _span_to_dict(span: Any) -> dict[str, Any]:
    ctx = span.context
    parent = span.parent.span_id if span.parent else None
    attrs = {k: _clean_attr(k, v) for k, v in (span.attributes or {}).items()}
    end_ns = span.end_time or span.start_time or 0
    start_ns = span.start_time or 0
    st = span.status.status_code.name if span.status else "UNSET"
    return {
        "trace_id": format(ctx.trace_id, "032x"),
        "span_id": format(ctx.span_id, "016x"),
        "parent_span_id": format(parent, "016x") if parent else None,
        "name": span.name,
        "zjl_trace_id": str(attrs.get("zjl.trace_id") or ""),
        "attributes": attrs,
        "status": st,
        "duration_ms": round((end_ns - start_ns) / 1_000_000, 2),
        "started_at": datetime.fromtimestamp(start_ns / 1e9, tz=UTC).isoformat() if start_ns else None,
    }


class LocalSpanExporter(SpanExporter):
    """内存 + JSONL 文件双写 SpanExporter（SimpleSpanProcessor 同步触发，无批处理延迟）"""

    def __init__(self, file_path: str = ""):
        self.file_path = file_path
        self._file_lock = threading.Lock()

    def export(self, spans) -> Any:
        from opentelemetry.sdk.trace.export import SpanExportResult

        rows = [_span_to_dict(s) for s in spans]
        with _LOCK:
            _SPANS.extend(rows)
        if self.file_path:
            try:
                with self._file_lock:
                    os.makedirs(os.path.dirname(os.path.abspath(self.file_path)), exist_ok=True)
                    with open(self.file_path, "a", encoding="utf-8") as f:
                        for r in rows:
                            f.write(json.dumps(r, ensure_ascii=False) + "\n")
            except OSError:
                pass  # 磁盘异常不阻断业务请求
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        return None


def setup_tracing(settings=None, *, force: bool = False) -> TracerProvider | None:
    global _PROVIDER, _GLOBAL_INSTRUMENTED
    from backend.app.core.config import get_settings

    s = settings or get_settings()
    if not s.otel_enabled and not force:
        return None
    if _PROVIDER is not None and not force:
        return _PROVIDER

    provider = TracerProvider(resource=Resource.create({"service.name": s.otel_service_name}))
    provider.add_span_processor(SimpleSpanProcessor(LocalSpanExporter(s.otel_trace_file)))
    if s.otel_exporter_otlp_endpoint:
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            provider.add_span_processor(SimpleSpanProcessor(OTLPSpanExporter(endpoint=s.otel_exporter_otlp_endpoint)))
        except Exception:  # noqa: BLE001, S110 采集端不可达时不影响本地 span 树
            pass
    trace.set_tracer_provider(provider)
    _PROVIDER = provider

    if not _GLOBAL_INSTRUMENTED:
        try:
            from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

            HTTPXClientInstrumentor().instrument()
        except Exception:  # noqa: BLE001, S110
            pass
        try:
            from opentelemetry.instrumentation.celery import CeleryInstrumentor

            CeleryInstrumentor().instrument()
        except Exception:  # noqa: BLE001, S110
            pass
        _GLOBAL_INSTRUMENTED = True
    return provider


def instrument_fastapi(app) -> None:
    """为 FastAPI 实例挂载 OTel 服务端 span（排除健康检查/指标端点防噪声）"""
    if getattr(app.state, "otel_instrumented", False):
        return
    if _PROVIDER is None:
        setup_tracing()
    try:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        FastAPIInstrumentor.instrument_app(app, tracer_provider=_PROVIDER, excluded_urls="health,metrics")
        app.state.otel_instrumented = True
    except Exception:  # noqa: BLE001, S110 埋点失败不阻断应用启动
        pass


def get_tracer():
    return trace.get_tracer("zjl.law.observability", tracer_provider=_PROVIDER)


@contextmanager
def start_span(name: str, attributes: dict[str, Any] | None = None, *, trace_id: str | None = None):
    from backend.app.observability.context import current_trace_id

    tid = trace_id or current_trace_id.get()
    attrs = dict(attributes or {})
    if tid:
        attrs["zjl.trace_id"] = tid
    token = None
    if tid:
        token = current_trace_id.set(tid)
    try:
        with get_tracer().start_as_current_span(name, attributes=attrs) as sp:
            try:
                yield sp
            except Exception as exc:
                sp.set_status(Status(StatusCode.ERROR, str(exc)[:200]))
                sp.record_exception(exc)
                raise
    finally:
        if token is not None:
            current_trace_id.reset(token)


def query_spans(trace_id: str, *, limit: int = 500) -> list[dict[str, Any]]:
    """按业务 trace_id（或 OTel trace_id hex）查询 span 列表"""
    with _LOCK:
        rows = [dict(r) for r in _SPANS if r["zjl_trace_id"] == trace_id or r["trace_id"] == trace_id]
    if not rows and trace_id:
        from backend.app.core.config import get_settings

        path = get_settings().otel_trace_file
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    lines = f.readlines()[-20000:]
                for line in lines:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if r.get("zjl_trace_id") == trace_id or r.get("trace_id") == trace_id:
                        rows.append(r)
            except OSError:
                pass
    return rows[:limit]


def build_span_tree(spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把扁平 span 列表组装成父子树（孤儿 span 归入 roots，不丢节点）"""
    nodes = [{**s, "children": []} for s in spans]
    by_id = {n["span_id"]: n for n in nodes}
    roots: list[dict[str, Any]] = []
    for n in nodes:
        pid = n.get("parent_span_id")
        if pid and pid in by_id and pid != n["span_id"]:
            by_id[pid]["children"].append(n)
        else:
            roots.append(n)
    return roots
