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
