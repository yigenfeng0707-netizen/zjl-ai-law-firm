"""JWT 与登录安全单元测试（SPEC 1.4.1/1.5）"""

import pytest

pytestmark = pytest.mark.unit

from backend.app.core.utils import AuthError, DomainError  # noqa: E402
from backend.app.models import User  # noqa: E402
from backend.app.security.jwt_service import (  # noqa: E402
    create_token_pair,
    decode_token,
    is_revoked,
    revoke_token,
)
from backend.app.security.login_service import (  # noqa: E402
    check_lock,
    hash_password,
    record_login_fail,
    record_login_success,
    remaining_attempts,
    verify_password,
)


def _make_user(db, username="lawyer_zhang", roles=None):
    user = User(username=username, email=f"{username}@lawfirm.cn", password_hash=hash_password("Password123!"))
    db.add(user)
    db.flush()
    return user


class TestPassword:
    def test_hash_and_verify(self):
        h = hash_password("S3cretPass!")
        assert h != "S3cretPass!"
        assert verify_password("S3cretPass!", h)
        assert not verify_password("wrong", h)


class TestJWT:
    def test_issue_and_decode(self, db):
        user = _make_user(db)
        access, refresh = create_token_pair(user, ["lawyer"])
        payload = decode_token(access)
        assert payload["sub"] == user.id
        assert payload["type"] == "access"

    def test_wrong_type_rejected(self, db):
        user = _make_user(db)
        _, refresh = create_token_pair(user, [])
        with pytest.raises(DomainError, match="令牌类型错误"):
            decode_token(refresh, expected_type="access")

    def test_invalid_token(self):
        with pytest.raises(DomainError):
            decode_token("garbage.token.here")

    def test_revoke_blocks_replay(self, db):
        """吊销后旧令牌不可再用（防重放）"""
        user = _make_user(db)
        access, _ = create_token_pair(user, [])
        jti = decode_token(access)["jti"]  # 吊销前先解析 jti
        revoke_token(jti)
        assert is_revoked(jti)
        with pytest.raises(DomainError, match="吊销"):
            decode_token(access)


class TestLoginLock:
    def test_success_clears_fails(self):
        record_login_fail("testuser_lock")
        record_login_success("testuser_lock")
        assert remaining_attempts("testuser_lock") >= 5

    def test_lock_after_max_failures(self):
        from backend.app.core.config import get_settings

        settings = get_settings()
        name = "testuser_bruteforce"
        for _ in range(settings.login_max_fail):
            record_login_fail(name)
        with pytest.raises(AuthError, match="锁定"):
            check_lock(name)

    def test_no_lock_before_threshold(self):
        name = "testuser_normal"
        record_login_fail(name)
        check_lock(name)  # 不抛异常
