"""限流 / 防重放 / 幂等键单元测试（SPEC 1.4.2 + 1.5）"""

import pytest

pytestmark = pytest.mark.unit

from backend.app.core.utils import DomainError  # noqa: E402
from backend.app.security.request_guard import (  # noqa: E402
    check_rate_limit,
    check_replay,
    idempotency_key,
    verify_csrf_token,
)


class TestRateLimit:
    def test_allows_under_limit(self):
        for _ in range(10):
            check_rate_limit("rl_ok", limit_per_minute=50)

    def test_blocks_over_limit(self):
        with pytest.raises(DomainError):
            for _ in range(60):
                check_rate_limit("rl_block", limit_per_minute=10)

    def test_blocks_when_clock_frozen_same_timestamp(self, monkeypatch):
        # 冻结时间戳（模拟同一计时器刻度突发）：ZSET 成员若不加唯一后缀会互相覆盖导致限流失效
        import backend.app.security.request_guard as rg

        monkeypatch.setattr(rg.time, "time", lambda: 1798000000.123456)
        key = f"rl_frozen_{__import__('uuid').uuid4().hex[:8]}"
        for _ in range(10):
            rg.check_rate_limit(key, limit_per_minute=10)
        with pytest.raises(DomainError):
            for _ in range(5):
                rg.check_rate_limit(key, limit_per_minute=10)


class TestRedisClientBackend:
    def test_defaults_to_real_redis_unless_explicit_fake(self, monkeypatch):
        # 防回归：生产未设置 TEST_USE_FAKE_REDIS 时必须走真实 Redis 客户端而非进程内 FakeStrictRedis
        import backend.app.security.redis_client as rc

        sentinel = object()
        monkeypatch.setattr(rc, "_client", None)
        monkeypatch.delenv("TEST_USE_FAKE_REDIS", raising=False)
        monkeypatch.delenv("REDIS_HOST_REAL", raising=False)
        monkeypatch.setattr(rc, "_create_client", lambda: sentinel)
        assert rc.get_redis() is sentinel

        monkeypatch.setattr(rc, "_client", None)
        monkeypatch.setenv("TEST_USE_FAKE_REDIS", "1")
        fake = rc.get_redis()
        assert type(fake).__name__ == "FakeStrictRedis"
        monkeypatch.setattr(rc, "_client", None)


class TestReplay:
    def test_missing_nonce_rejected(self):
        with pytest.raises(DomainError, match="Nonce"):
            check_replay(None)

    def test_same_nonce_rejected(self):
        check_replay("nonce-1")
        with pytest.raises(DomainError, match="重放"):
            check_replay("nonce-1")

    def test_different_nonce_ok(self):
        check_replay("nonce-2")
        check_replay("nonce-3")


class TestIdempotency:
    def test_first_call_returns_none(self):
        assert idempotency_key("idem-1") is None

    def test_second_call_returns_marker(self):
        idempotency_key("idem-2")
        assert idempotency_key("idem-2") is not None


class TestCsrf:
    def test_missing_token(self):
        with pytest.raises(DomainError, match="CSRF"):
            verify_csrf_token("sess-1", None)

    def test_mismatch(self):
        from backend.app.security.request_guard import issue_csrf_token

        token = issue_csrf_token("sess-2")
        with pytest.raises(DomainError):
            verify_csrf_token("sess-2", token[:-1] + "x")

    def test_match_ok(self):
        from backend.app.security.request_guard import issue_csrf_token

        token = issue_csrf_token("sess-3")
        verify_csrf_token("sess-3", token)
