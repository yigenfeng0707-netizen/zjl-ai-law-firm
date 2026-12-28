"""Cookie 会话与 CSRF 回归测试（V3.0 R2-05 / SPEC SEC-01/02）"""

from __future__ import annotations

import secrets

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.unit

from backend.app.db.session import Base, engine  # noqa: E402
from backend.app.main import create_app  # noqa: E402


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


def _register(client, username: str):
    return client.post(
        "/api/v1/auth/register",
        json={"username": username, "password": "Password123!", "email": f"{username}@x.cn"},
    )


def _nonce() -> dict:
    return {"X-Request-Nonce": secrets.token_hex(12)}


class TestCookieSession:
    def test_cookie_attributes_and_csrf_enforcement(self, client):
        client.cookies.clear()
        username = f"cookie_{secrets.token_hex(4)}"
        r = _register(client, username)
        assert r.status_code == 200, r.text
        set_cookies = r.headers.get_list("set-cookie")
        joined = "\n".join(set_cookies)
        assert "zjl_access_token=" in joined and "HttpOnly" in joined
        assert "zjl_refresh_token=" in joined and "Path=/api/v1/auth" in joined
        assert "zjl_csrf=" in joined

        # 无 localStorage/Bearer，仅凭 Cookie 可访问受保护接口
        r = client.get("/api/v1/auth/me")
        assert r.status_code == 200, r.text
        assert r.json()["username"] == username

        # Cookie 认证的写请求缺少 CSRF → 拦截
        r = client.post("/api/v1/auth/mfa/setup", headers=_nonce(), json={})
        assert r.status_code == 400
        assert r.json()["code"] in ("CSRF_MISSING", "CSRF_INVALID")

        # 携带 Cookie 中的 CSRF token → 放行
        csrf = client.cookies.get("zjl_csrf")
        assert csrf
        r = client.post(
            "/api/v1/auth/mfa/setup",
            headers={**_nonce(), "X-CSRF-Token": csrf},
            json={},
        )
        assert r.status_code == 200, r.text

    def test_cookie_refresh_and_logout(self, client):
        client.cookies.clear()
        username = f"cookie2_{secrets.token_hex(4)}"
        r = _register(client, username)
        assert r.status_code == 200
        old_access = client.cookies.get("zjl_access_token")
        assert old_access

        # 空 body 刷新：从 httpOnly refresh cookie 读取
        r = client.post("/api/v1/auth/refresh", json={})
        assert r.status_code == 200, r.text
        new_access = client.cookies.get("zjl_access_token")
        assert new_access and new_access != old_access

        # 登出：吊销会话并清除 Cookie
        r = client.post("/api/v1/auth/logout", json={})
        assert r.status_code == 200, r.text
        assert not client.cookies.get("zjl_access_token")
        assert not client.cookies.get("zjl_refresh_token")
        r = client.get("/api/v1/auth/me")
        assert r.status_code == 401
