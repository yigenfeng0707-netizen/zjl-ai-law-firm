"""核心工具：时间、ID生成、通用异常"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any


def utcnow() -> datetime:
    """统一 UTC 时间（数据库全部存 UTC）"""
    return datetime.now(UTC)


def gen_id(prefix: str = "") -> str:
    """生成带前缀的唯一 ID，便于审计日志可读"""
    return f"{prefix}{uuid.uuid4().hex}" if prefix else uuid.uuid4().hex


class DomainError(Exception):
    """领域错误基类（映射 HTTP 状态由 api 层处理）"""

    def __init__(self, message: str, code: str = "DOMAIN_ERROR", details: Any = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.details = details


class PermissionDeniedError(DomainError):
    """SPEC 1.5 防越权：RBAC 或行级权限拒绝"""

    def __init__(self, message: str = "无权限执行此操作"):
        super().__init__(message, code="PERMISSION_DENIED")


class AuthError(DomainError):
    def __init__(self, message: str = "认证失败", code: str = "AUTH_ERROR"):
        super().__init__(message, code=code)
