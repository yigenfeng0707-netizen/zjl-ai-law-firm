"""
限流 + 防重放 + CSRF（SPEC 1.5：防注入、防XSS、防IDOR越权、防重放攻击）

- 限流：滑动窗口（Redis ZSET），按用户/分 IP 计数
- 防重放：X-Request-Nonce + 时间窗，同一 nonce 仅可使用一次
- CSRF：State-Token 双提交（敏感操作要求 X-CSRF-Token 与会话绑定值一致）
- 幂等：X-Idempotency-Key，写操作短窗口内同键返回首次结果
"""

from __future__ import annotations

import hashlib
import time
import uuid
from typing import Any

from backend.app.core.config import get_settings
from backend.app.core.utils import DomainError
from backend.app.security.redis_client import get_redis

_RATE_PREFIX = "rate:"
_NONCE_PREFIX = "replay:"
_CSRF_PREFIX = "csrf:"
_IDEM_PREFIX = "idem:"


def check_rate_limit(key: str, limit_per_minute: int | None = None) -> None:
    """滑动窗口限流；超限抛 429 领域错误"""
    settings = get_settings()
    limit = limit_per_minute or settings.rate_limit_per_minute
    r = get_redis()
    now = time.time()
    window_key = f"{_RATE_PREFIX}{key}"
    # 成员加唯一后缀：防止同时间刻度（Windows 计时器粒度/高并发微秒碰撞）请求覆盖同一 ZSET member 导致计数丢失
    member = f"{now:.6f}:{uuid.uuid4().hex[:12]}"
    pipe = r.pipeline()
    pipe.zremrangebyscore(window_key, 0, now - 60)
    pipe.zadd(window_key, {member: now})
    pipe.zcard(window_key)
    pipe.expire(window_key, 90)
    _, _, count, _ = pipe.execute()
    if count > limit:
        raise DomainError("请求过于频繁，请稍后再试", code="RATE_LIMITED", details={"retry_after": 60})


def check_replay(nonce: str | None, window_seconds: int | None = None) -> None:
    """防重放：nonce 在窗口内必须唯一且未用过"""
    if not nonce:
        # 未携带 nonce 的写请求一律拒绝（SPEC 防重放）
        raise DomainError("缺少 X-Request-Nonce", code="MISSING_NONCE")
    settings = get_settings()
    window = window_seconds or settings.replay_window_seconds
    r = get_redis()
    key = f"{_NONCE_PREFIX}{hashlib.sha256(nonce.encode()).hexdigest()}"
    if not r.set(key, "1", nx=True, ex=window):
        raise DomainError("检测到重放请求", code="REPLAY_DETECTED")


def issue_csrf_token(session_key: str) -> str:
    """生成/复用与当前用户绑定的 CSRF token。

    同一用户多标签页共用同一 token（避免刷新/多页互相失效）；TTL 与 refresh 会话一致。
    """
    import uuid

    settings = get_settings()
    r = get_redis()
    key = f"{_CSRF_PREFIX}{session_key}"
    existing = r.get(key)
    if existing:
        r.expire(key, settings.jwt_refresh_expire_days * 86400)
        return str(existing)
    token = uuid.uuid4().hex
    r.set(key, token, ex=settings.jwt_refresh_expire_days * 86400)
    return token


def clear_csrf_token(session_key: str) -> None:
    get_redis().delete(f"{_CSRF_PREFIX}{session_key}")


def verify_csrf_token(session_key: str, token: str | None) -> None:
    if not token:
        raise DomainError("缺少 X-CSRF-Token", code="CSRF_MISSING")
    r = get_redis()
    stored = r.get(f"{_CSRF_PREFIX}{session_key}")
    if not stored or stored != token:
        raise DomainError("CSRF 校验失败", code="CSRF_INVALID")


def idempotency_key(key: str, ttl: int = 600) -> str | None:
    """幂等键申请；返回 None 表示首次执行，返回字符串表示已有执行标识（应返回首次结果）

    SPEC 1.4.2：全流程幂等，所有接口、任务、编排节点支持幂等，杜绝重复执行
    """
    r = get_redis()
    marker = f"{_IDEM_PREFIX}{hashlib.sha256(key.encode()).hexdigest()}"
    if r.set(marker, "1", nx=True, ex=ttl):
        return None
    return marker


def store_idempotent_result(key: str, result: Any, ttl: int = 600) -> None:
    import json

    r = get_redis()
    marker = f"{_IDEM_PREFIX}{hashlib.sha256(key.encode()).hexdigest()}"
    r.setex(marker, ttl, json.dumps({"cached": True, "result": result}, ensure_ascii=False, default=str))
