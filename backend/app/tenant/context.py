"""租户上下文（请求级 / 后台任务级）：ContextVar 隔离与跨租户白名单作用域"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token

from backend.app.core.utils import DomainError

DEFAULT_TENANT_ID = "default"
TENANT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

_current_tenant_id: ContextVar[str] = ContextVar("current_tenant_id", default=DEFAULT_TENANT_ID)
_cross_tenant_depth: ContextVar[int] = ContextVar("cross_tenant_depth", default=0)


def get_current_tenant_id() -> str:
    return _current_tenant_id.get()


def set_current_tenant_id(tenant_id: str) -> Token[str]:
    return _current_tenant_id.set(validate_tenant_id(tenant_id))


def reset_current_tenant_id(token: Token[str]) -> None:
    _current_tenant_id.reset(token)


def validate_tenant_id(tenant_id: str) -> str:
    if not isinstance(tenant_id, str) or not TENANT_ID_RE.match(tenant_id):
        raise DomainError("非法的租户标识（仅允许字母/数字开头，含 _ 或 -，长度 1-64）", code="INVALID_TENANT_ID")
    return tenant_id


@contextmanager
def tenant_context(tenant_id: str) -> Iterator[str]:
    tid = validate_tenant_id(tenant_id)
    tok = _current_tenant_id.set(tid)
    try:
        yield tid
    finally:
        _current_tenant_id.reset(tok)


@contextmanager
def cross_tenant_scope() -> Iterator[None]:
    """显式跨租户作用域（仅限审计链校验、全局锚定、平台超管运维任务）"""
    depth_tok = _cross_tenant_depth.set(_cross_tenant_depth.get() + 1)
    try:
        yield
    finally:
        _cross_tenant_depth.reset(depth_tok)


def is_cross_tenant_scope() -> bool:
    return _cross_tenant_depth.get() > 0
