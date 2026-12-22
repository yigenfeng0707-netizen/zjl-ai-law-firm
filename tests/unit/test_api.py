"""API 端到端单元测试（TestClient + SQLite，覆盖核心业务路径）"""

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
    # 注入内置 RBAC 种子（模块级只执行一次）+ 授予 e2e 用户 admin 角色
    from backend.app.db.session import get_session_sync
    from backend.app.rbac.service import seed_rbac

    db = get_session_sync()
    try:
        seed_rbac(db)
    finally:
        db.close()
    return TestClient(app, base_url="http://testserver")


def _register_and_login(client, username="e2e_user", grant_admin=True):
    r = client.post(
        "/api/v1/auth/register",
        json={"username": username, "password": "Password123!", "email": f"{username}@x.cn"},
    )
    assert r.status_code == 200, r.text
    tokens = r.json()
    if not grant_admin:
        return tokens
    # 授予 admin 角色以便走通案件流程（行级隔离是独立测试）
    from backend.app.db.session import get_session_sync
    from backend.app.models import Role, User, UserRole

    db = get_session_sync()
    try:
        user = db.query(User).filter(User.username == username).one()
        admin = db.query(Role).filter(Role.code == "admin").one()
        if not db.query(UserRole).filter(UserRole.user_id == user.id, UserRole.role_id == admin.id).first():
            db.add(UserRole(user_id=user.id, role_id=admin.id))
            db.commit()
    finally:
        db.close()
    return tokens


def _h(tokens):
    """每次调用生成新 nonce（防重放要求每请求唯一）"""
    return {"Authorization": f"Bearer {tokens['access_token']}", "X-Request-Nonce": secrets.token_hex(12)}


class TestAuthFlow:
    def test_register_login_refresh(self, client):
        tokens = _register_and_login(client, "e2e_a")
        assert tokens["access_token"]
        assert tokens["csrf_token"]

        r = client.post("/api/v1/auth/login", json={"username": "e2e_a", "password": "Password123!"})
        assert r.status_code == 200

        r = client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": tokens["refresh_token"]},
        )
        assert r.status_code == 200

    def test_login_wrong_password(self, client):
        _register_and_login(client, "e2e_b")
        r = client.post("/api/v1/auth/login", json={"username": "e2e_b", "password": "wrong-password-x"})
        assert r.status_code in (401, 403)

    def test_me_after_login(self, client):
        tokens = _register_and_login(client, "e2e_c")
        r = client.get("/api/v1/auth/me", headers=_h(tokens))
        assert r.status_code == 200
        assert r.json()["username"] == "e2e_c"

    def test_me_unauthenticated(self, client):
        r = client.get("/api/v1/auth/me")
        assert r.status_code == 401


class TestCaseFlow:
    def _full_setup(self, client, username):
        tokens = _register_and_login(client, username)
        # 客户（每次请求用新 headers，防 nonce 重放）
        r = client.post("/api/v1/cases/clients", headers=_h(tokens), json={"name": "测试客户"}, params={})
        assert r.status_code == 200, r.text
        client_id = r.json()["id"]
        return tokens, client_id

    def test_create_client_masked_response(self, client):
        tokens, _ = self._full_setup(client, "e2e_d")
        # 列表中客户名不得明文返回（脱敏）
        r = client.post("/api/v1/cases/clients", headers=_h(tokens), json={"name": "张三丰"})
        assert r.status_code == 200
        assert r.json()["name_masked"] != "张三丰"

    def test_create_and_get_case(self, client):
        tokens, client_id = self._full_setup(client, "e2e_e")
        r = client.post(
            "/api/v1/cases",
            headers=_h(tokens),
            json={"title": "买卖合同纠纷", "client_id": client_id, "risk_level": "medium"},
        )
        assert r.status_code == 200, r.text
        case = r.json()
        assert case["case_no"].startswith("ZJL-")

        r = client.get(f"/api/v1/cases/{case['id']}", headers=_h(tokens))
        assert r.status_code == 200

    def test_row_level_isolation(self, client):
        """另一个注册用户看不到我的案件"""
        tokens_a, client_id = self._full_setup(client, "e2e_f")
        r = client.post("/api/v1/cases", headers=_h(tokens_a), json={"title": "涉密案件", "client_id": client_id})
        case_id = r.json()["id"]

        tokens_b = _register_and_login(client, "e2e_g", grant_admin=False)
        r = client.get(f"/api/v1/cases/{case_id}", headers=_h(tokens_b))
        assert r.status_code == 403  # 行级权限拦截


class TestHealthAndAudit:
    def test_health(self, client):
        r = client.get("/api/v1/health")
        assert r.status_code == 200
        assert r.json()["status"] in ("ok", "degraded")

    def test_audit_requires_permission(self, client):
        tokens = _register_and_login(client, "e2e_h", grant_admin=False)
        r = client.get("/api/v1/audit", headers=_h(tokens))
        # client 角色无 audit:read
        assert r.status_code == 403
