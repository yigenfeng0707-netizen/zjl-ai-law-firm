"""跨线程/跨组件传播的请求级业务上下文（trace_id / case_id / 最近 LLM 用量 ID）"""

from __future__ import annotations

from contextvars import ContextVar

current_trace_id: ContextVar[str] = ContextVar("zjl_trace_id", default="")
current_case_id: ContextVar[str] = ContextVar("zjl_case_id", default="")
current_agent_name: ContextVar[str] = ContextVar("zjl_current_agent_name", default="")
last_usage_id: ContextVar[str] = ContextVar("zjl_last_usage_id", default="")


def effective_trace_id(explicit: str | None = None) -> str:
    return explicit or current_trace_id.get() or ""


def effective_case_id(explicit: str | None = None) -> str:
    return explicit or current_case_id.get() or ""
