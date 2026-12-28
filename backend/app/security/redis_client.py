"""
Redis 客户端封装（SPEC 1.4.1：缓存/队列；单测可切 fakeredis）

用途：JWT 吊销 / 登录锁定计数 / 限流计数 / 幂等键 / 防重放 nonce
"""

from __future__ import annotations

import os
from typing import Any

try:
    import redis.asyncio as aioredis  # noqa: F401
except ImportError:  # pragma: no cover
    aioredis = None  # type: ignore[assignment]

import redis as sync_redis

from backend.app.core.config import get_settings


def _create_client() -> sync_redis.Redis:
    settings = get_settings()
    return sync_redis.Redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_timeout=5,
        socket_connect_timeout=5,
        health_check_interval=30,
    )


_client: sync_redis.Redis | None = None


def get_redis() -> sync_redis.Redis:
    """全局同步客户端；仅显式 TEST_USE_FAKE_REDIS=1（单测/E2E）使用 fakeredis，生产与集成默认真实 Redis"""
    global _client
    if _client is not None:
        return _client
    if os.getenv("TEST_USE_FAKE_REDIS", "0") == "1" and not os.getenv("REDIS_HOST_REAL"):
        try:
            import fakeredis

            _client = fakeredis.FakeStrictRedis(decode_responses=True)
            return _client
        except ImportError:
            pass
    _client = _create_client()
    return _client


def set_redis_for_test(client: Any) -> None:
    """注入测试用客户端"""
    global _client
    _client = client
