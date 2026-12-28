"""TOTP MFA 单元与 API 流程测试（V3.0 R2-04 / SPEC SEC-01）"""

from __future__ import annotations

import base64
import secrets

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.unit

from backend.app.crypto.service import decrypt_field  # noqa: E402
from backend.app.db.session import Base, engine  # noqa: E402
from backend.app.main import create_app  # noqa: E402
from backend.app.models import AuditLog, User  # noqa: E402
from backend.app.security.mfa_service import (  # noqa: E402
    consume_recovery_code,
    generate_recovery_codes,
    hash_recovery_codes,
    totp_code,
    verify_totp,
)


@pytest.fixture(scope="module")
def client():
    Base.metadata.create_all(engine)
    app = create_app()
    from backend.app.db.session import get_session_sync
    from backend.app.rbac.service import seed_rbac

    db = get_session_sync()
    try:
        seed_rbac(db)
    finally:
        db.close()
    return TestClient(app, base_url="http://testserver")


def _headers(tokens: dict) -> dict:
    return {"Authorization": f"Bearer {tokens['access_token']}", "X-Request-Nonce": secrets.token_hex(12)}


def _register(client, username: str) -> dict:
    r = client.post(
        "/api/v1/auth/register",
        json={"username": username, "password": "Password123!", "email": f"{username}@x.cn"},
    )
    assert r.status_code == 200, r.text
    return r.json()


class TestTotpPrimitives:
    def test_rfc6238_vector(self):
        # RFC 6238 附录 B：ASCII 密钥 "12345678901234567890"，T=59s，SHA1 截断 6 位 = 287082
        secret = base64.b32encode(b"12345678901234567890").decode().rstrip("=")
        assert totp_code(secret, for_time=59) == "287082"
        assert verify_totp(secret, "287082", for_time=59) is True

    def test_totp_window_and_invalid_input(self):
        secret = base64.b32encode(b"12345678901234567890").decode().rstrip("=")
        current = totp_code(secret, for_time=1000)
        assert verify_totp(secret, current, for_time=1000) is True
        assert verify_totp(secret, current, for_time=1030) is True  # +1 窗口容忍
        assert verify_totp(secret, current, for_time=1090) is False
        assert verify_totp(secret, "12345", for_time=1000) is False
        assert verify_totp(secret, "abcdef", for_time=1000) is False

    def test_recovery_codes_are_single_use_and_hashed(self):
        codes = generate_recovery_codes()
        assert len(codes) == 8
        hashes = hash_recovery_codes(codes)
        assert codes[0] not in hashes
        remaining = consume_recovery_code(hashes, codes[0])
        assert remaining is not None and codes[0] not in remaining
        assert consume_recovery_code(remaining, codes[0]) is None
        assert consume_recovery_code(hashes, "wrong-code") is None


class TestMfaApiFlow:
    def test_setup_enable_login_disable(self, client, db):
        username = f"mfa_{secrets.token_hex(4)}"
        tokens = _register(client, username)

        # 1) 初始化
        r = client.post("/api/v1/auth/mfa/setup", headers=_headers(tokens), json={})
        assert r.status_code == 200, r.text
        setup = r.json()
        secret = setup["secret"]
        assert secret and setup["otpauth_uri"].startswith("otpauth://totp/")
        db.expire_all()
        user = db.query(User).filter(User.username == username).one()
        assert user.mfa_enabled is False
        assert user.mfa_secret_encrypted != secret
        assert decrypt_field(user.mfa_secret_encrypted) == secret

        # 2) 错误动态码不可启用
        r = client.post("/api/v1/auth/mfa/enable", headers=_headers(tokens), json={"code": "000000"})
        assert r.status_code == 400
        assert r.json()["code"] == "MFA_INVALID"

        # 3) 正确动态码启用，返回一次性恢复码
        r = client.post("/api/v1/auth/mfa/enable", headers=_headers(tokens), json={"code": totp_code(secret)})
        assert r.status_code == 200, r.text
        recovery = r.json()["recovery_codes"]
        assert len(recovery) == 8
        db.expire_all()
        user = db.query(User).filter(User.username == username).one()
        assert user.mfa_enabled is True
        assert recovery[0] not in (user.mfa_recovery_hashes or "")

        # 4) 登录必须提供动态码
        r = client.post("/api/v1/auth/login", json={"username": username, "password": "Password123!"})
        assert r.status_code == 401
        assert r.json()["code"] == "MFA_REQUIRED"
        r = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": "Password123!", "mfa_code": "incorrect"},
        )
        assert r.status_code == 401
        assert r.json()["code"] == "MFA_INVALID"
        r = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": "Password123!", "mfa_code": totp_code(secret)},
        )
        assert r.status_code == 200, r.text
        fresh = r.json()

        # 5) 恢复码可登录一次，二次使用被拒
        r = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": "Password123!", "mfa_code": recovery[0]},
        )
        assert r.status_code == 200, r.text
        r = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": "Password123!", "mfa_code": recovery[0]},
        )
        assert r.status_code == 401 and r.json()["code"] == "MFA_INVALID"

        # 6) 关闭 MFA 需动态码并写审计
        r = client.post(
            "/api/v1/auth/mfa/disable",
            headers=_headers(fresh),
            json={"code": totp_code(secret)},
        )
        assert r.status_code == 200, r.text
        db.expire_all()
        user = db.query(User).filter(User.username == username).one()
        assert user.mfa_enabled is False
        assert user.mfa_secret_encrypted is None
        assert db.query(AuditLog).filter(AuditLog.action == "MFA_DISABLED", AuditLog.actor_id == user.id).count() == 1

        # 7) 关闭后登录无需动态码
        r = client.post("/api/v1/auth/login", json={"username": username, "password": "Password123!"})
        assert r.status_code == 200, r.text

    def test_me_exposes_mfa_enabled(self, client):
        username = f"mfa_me_{secrets.token_hex(4)}"
        tokens = _register(client, username)
        r = client.get("/api/v1/auth/me", headers=_headers(tokens))
        assert r.status_code == 200
        assert r.json()["mfa_enabled"] is False
