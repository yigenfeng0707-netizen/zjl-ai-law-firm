"""R4-01 多租户隔离专项测试（SEC-05 / SCALE-01）：0 绕过、配额、停用、配置覆盖、对象前缀、迁移表一致性"""

from __future__ import annotations

import secrets

import jwt as pyjwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.app.core.config import get_settings
from backend.app.core.utils import DomainError
from backend.app.crypto.service import encrypt_field
from backend.app.db.session import Base, engine, get_session_sync
from backend.app.main import create_app
from backend.app.models import (
    Case,
    CaseDocument,
    Client,
    Role,
    User,
    UserRole,
)
from backend.app.rbac.service import seed_rbac
from backend.app.security.login_service import hash_password
from backend.app.storage import minio_store
from backend.app.tenant.context import cross_tenant_scope, tenant_context
from backend.app.tenant.orm import SHARED_PLATFORM_TABLES
from backend.app.tenant.service import invalidate_tenant_cache

pytestmark = pytest.mark.unit


class _NonceClient:
    def __init__(self, c: TestClient):
        self._c = c

    def request(self, method, url, **kw):
        h = dict(kw.pop("headers", {}) or {})
        h["X-Request-Nonce"] = secrets.token_hex(12)
        return self._c.request(method, url, headers=h, **kw)

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def post(self, url, **kw):
        return self.request("POST", url, **kw)

    def patch(self, url, **kw):
        return self.request("PATCH", url, **kw)


@pytest.fixture(scope="module")
def client():
    Base.metadata.create_all(engine)
    db = get_session_sync()
    try:
        seed_rbac(db)
    finally:
        db.close()
    app = create_app()
    with TestClient(app, base_url="http://testserver") as c:
        yield _NonceClient(c)


def _mk_user(username_prefix: str, roles: list[str], tenant_id: str = "default") -> tuple[User, str]:
    uname = f"{username_prefix}_{secrets.token_hex(4)}"
    password = "TenantPass123!"
    db = get_session_sync()
    try:
        with tenant_context(tenant_id):
            u = User(
                username=uname,
                email=f"{uname}@example.cn",
                password_hash=hash_password(password),
                real_name_encrypted=encrypt_field(uname),
                is_active=True,
                tenant_id=tenant_id,
            )
            db.add(u)
            db.flush()
            for rc in roles:
                r = db.execute(select(Role).where(Role.code == rc)).scalar_one()
                db.add(UserRole(user_id=u.id, role_id=r.id))
            db.commit()
            db.refresh(u)
            return u, password
    finally:
        db.close()


def _login(client: _NonceClient, username: str, password: str) -> dict:
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    client._c.cookies.clear()  # 避免多账号测试间 httpOnly Cookie 串扰
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _make_client_and_case(h: dict, client: _NonceClient, tag: str) -> tuple[str, str]:
    rc = client.post("/api/v1/cases/clients", json={"name": f"{tag}客户", "is_enterprise": True}, headers=h)
    assert rc.status_code in (200, 201), rc.text
    cid = rc.json()["id"]
    rc2 = client.post("/api/v1/cases", json={"title": f"{tag}案件", "client_id": cid}, headers=h)
    assert rc2.status_code in (200, 201), rc2.text
    return cid, rc2.json()["id"]


def _create_tenant_b(client: _NonceClient, h_super: dict, prefix: str = "tnt_b") -> tuple[str, dict, str]:
    tid = f"{prefix}_{secrets.token_hex(3)}"
    admin_name = f"{tid}_admin"
    r = client.post(
        "/api/v1/tenants",
        json={
            "tenant_id": tid,
            "name": f"{tid}律所",
            "max_cases": 0,
            "max_users": 0,
            "admin": {"username": admin_name, "password": "TenantPass123!", "email": f"{admin_name}@b.cn"},
        },
        headers=h_super,
    )
    assert r.status_code == 200, r.text
    hb = _login(client, admin_name, "TenantPass123!")
    return tid, hb, admin_name


def _super_headers(client: _NonceClient) -> dict:
    u, pwd = _mk_user("plat_sa", ["super_admin"])
    return _login(client, u.username, pwd)


def test_metadata_all_business_tables_have_tenant_id():
    non_shared = [t for t in Base.metadata.sorted_tables if t.name not in SHARED_PLATFORM_TABLES]
    assert len(non_shared) == 29
    for t in non_shared:
        col = t.c.get("tenant_id")
        assert col is not None, f"{t.name} 缺少 tenant_id"
        assert col.nullable is False
        assert col.server_default is not None
        idx_names = {ix.name for ix in t.indexes}
        assert f"ix_{t.name}_tenant_id" in idx_names
    assert len(SHARED_PLATFORM_TABLES) == 14


def test_tenant_creation_and_jwt_tid(client):
    h_super = _super_headers(client)
    tid, hb, _ = _create_tenant_b(client, h_super)

    payload = pyjwt.decode(hb["Authorization"][7:], get_settings().secret_key, algorithms=["HS256"])
    assert payload["tid"] == tid

    r = client.get("/api/v1/tenants/current", headers=hb)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["tenant_id"] == tid and body["acting_tenant_id"] == tid
    assert body["status"] == "active"

    # 默认租户种子与超管非超管权限边界
    u_b, _ = _mk_user("b_plain", ["lawyer"], tenant_id=tid)
    hb_plain = _login(client, u_b.username, "TenantPass123!")
    assert client.get("/api/v1/tenants", headers=hb_plain).status_code == 403
    assert client.post("/api/v1/tenants", json={"name": "x"}, headers=hb_plain).status_code == 403

    # 重复创建同一 tenant_id → 409
    dup = client.post("/api/v1/tenants", json={"tenant_id": tid, "name": "dup"}, headers=h_super)
    assert dup.status_code == 409 and dup.json()["code"] == "TENANT_EXISTS"
    # 非法 tenant_id → 400
    bad = client.post("/api/v1/tenants", json={"tenant_id": "非法 id!", "name": "bad"}, headers=h_super)
    assert bad.status_code == 400 and bad.json()["code"] == "INVALID_TENANT_ID"


def test_cross_tenant_isolation_zero_bypass(client):
    h_super = _super_headers(client)
    tid_b, hb, _ = _create_tenant_b(client, h_super)
    u_a, pwd_a = _mk_user("tenant_a_admin", ["admin", "lawyer"])
    ha = _login(client, u_a.username, pwd_a)

    cli_a, case_a = _make_client_and_case(ha, client, "A方")
    cli_b, case_b = _make_client_and_case(hb, client, "B方")
    assert cli_a != cli_b and case_a != case_b

    # 跨租户允许相同 case_no（租户内复合唯一）；同租户重复 case_no 被数据库拒绝
    db = get_session_sync()
    try:
        cb = db.get(Case, case_b, execution_options={"skip_tenant_filter": True})
        same_no = f"ZJL-SAME-{secrets.token_hex(2)}"
        cb.case_no = same_no
        ca = db.get(Case, case_a, execution_options={"skip_tenant_filter": True})
        ca.case_no = same_no
        db.commit()
        assert cb.tenant_id == tid_b and ca.tenant_id == "default"

        db.add(Case(tenant_id=tid_b, case_no=same_no, title="同租户重号", client_id=cli_b))
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()
    finally:
        db.close()

    # A 列表不含 B 案件
    la = client.get("/api/v1/cases", headers=ha).json()["items"]
    assert case_a in [c["id"] for c in la]
    assert case_b not in [c["id"] for c in la]

    # 双向跨租户访问全部 403/404（0 绕过）
    checks = [
        client.get(f"/api/v1/cases/{case_b}", headers=ha),
        client.get(f"/api/v1/cases/{case_a}", headers=hb),
        client.post(f"/api/v1/cases/{case_b}/members", json={"user_id": u_a.id}, headers=ha),
        client.get(f"/api/v1/cases/{case_b}/documents", headers=ha),
        client.post(
            f"/api/v1/cases/{case_b}/documents",
            files={"file": ("a.txt", b"hello", "text/plain")},
            headers=ha,
        ),
        client.get(f"/api/v1/crm/clients/{cli_b}/timeline", headers=ha),
        client.get(f"/api/v1/crm/clients/{cli_a}/timeline", headers=hb),
        client.get(f"/api/v1/doc-workbench/cases/{case_b}/workspaces", headers=ha),
        client.post(
            "/api/v1/crm/tickets",
            json={"client_id": cli_b, "title": "越权工单", "description": "跨租户客户建工单"},
            headers=ha,
        ),
        client.post(
            "/api/v1/crm/tickets",
            json={"client_id": cli_b, "title": "越权工单2", "description": "跨租户案件建工单", "case_id": case_a},
            headers=hb,
        ),
    ]
    for resp in checks:
        assert resp.status_code in (403, 404), f"跨租户未拦截：{resp.status_code} {resp.text}"

    # Session 级 ORM 钩子：db.get / 聚合 / 跨租户显式作用域
    db = get_session_sync()
    try:
        with tenant_context(tid_b):
            assert db.get(Case, case_a) is None
            assert db.get(Case, case_b) is not None
            visible_ids = {c.id for c in db.query(Case).all()}
            assert case_b in visible_ids and case_a not in visible_ids
        with cross_tenant_scope():
            assert db.get(Case, case_a) is not None

        # 全局审计哈希链跨租户仍保持单链完整可验证
        from backend.app.audit.service import verify_chain

        ok, n, broken = verify_chain(db)
        assert ok and n > 0 and broken == []
    finally:
        db.close()

    # 尝试伪造写入 tenant_id：非 cross 作用域 before_flush 强制覆盖为当前租户
    db = get_session_sync()
    try:
        with tenant_context("default"):
            c_forge = Client(name_encrypted=encrypt_field("伪造归属测试"), tenant_id=tid_b)
            db.add(c_forge)
            db.commit()
            assert c_forge.tenant_id == "default"
    finally:
        db.close()


def test_tenant_header_switch_and_suspension(client):
    h_super = _super_headers(client)
    tid_b, hb, admin_b_name = _create_tenant_b(client, h_super)
    _, case_b = _make_client_and_case(hb, client, "切换B")
    _, case_a = _make_client_and_case(h_super, client, "默认A")

    # 普通租户用户禁止 X-Tenant-Id 切换
    r_forbid = client.get("/api/v1/cases", headers={**hb, "X-Tenant-Id": "default"})
    assert r_forbid.status_code == 403 and r_forbid.json()["code"] == "TENANT_FORBIDDEN"

    # 平台超管 impersonate 到 B：只看见 B 数据，响应头带 X-Tenant-Id
    r_imp = client.get("/api/v1/cases", headers={**h_super, "X-Tenant-Id": tid_b})
    assert r_imp.status_code == 200 and r_imp.headers.get("x-tenant-id") == tid_b
    imp_ids = [c["id"] for c in r_imp.json()["items"]]
    assert case_b in imp_ids and case_a not in imp_ids

    # 超管切换不存在租户 → 404
    r_404 = client.get("/api/v1/cases", headers={**h_super, "X-Tenant-Id": "tnt_no_such"})
    assert r_404.status_code == 404 and r_404.json()["code"] == "TENANT_NOT_FOUND"

    # 停用 B → B 既有令牌请求与重新登录均 403；恢复 active 后恢复可用
    rp = client.patch(f"/api/v1/tenants/{tid_b}", json={"status": "suspended"}, headers=h_super)
    assert rp.status_code == 200
    r_after = client.get("/api/v1/cases", headers=hb)
    assert r_after.status_code == 403 and r_after.json()["code"] == "TENANT_SUSPENDED"
    r_login = client.post("/api/v1/auth/login", json={"username": admin_b_name, "password": "TenantPass123!"})
    assert r_login.status_code == 403 and r_login.json()["code"] == "TENANT_SUSPENDED"

    rp2 = client.patch(f"/api/v1/tenants/{tid_b}", json={"status": "active"}, headers=h_super)
    assert rp2.status_code == 200
    invalidate_tenant_cache(tid_b)
    assert client.get("/api/v1/cases", headers=hb).status_code == 200


def test_quotas_max_cases_and_max_users(client):
    h_super = _super_headers(client)
    tid_b, hb, _ = _create_tenant_b(client, h_super)
    _, case_id_b = _make_client_and_case(hb, client, "配额首案")

    r = client.patch(f"/api/v1/tenants/{tid_b}", json={"max_cases": 1}, headers=h_super)
    assert r.status_code == 200
    # B 已有 1 案，第 2 案触发配额
    db = get_session_sync()
    try:
        cb = db.get(Case, case_id_b, execution_options={"skip_tenant_filter": True})
        cid_b = cb.client_id
    finally:
        db.close()
    r2 = client.post("/api/v1/cases", json={"title": "超额案件", "client_id": cid_b}, headers=hb)
    assert r2.status_code == 403 and r2.json()["code"] == "TENANT_QUOTA_EXCEEDED"

    # default 租户 max_users 配额限制公开注册
    u_pre, _ = _mk_user("default_pre", ["client"])
    assert u_pre.id
    r_mu = client.patch("/api/v1/tenants/default", json={"max_users": 1}, headers=h_super)
    assert r_mu.status_code == 200
    r_reg = client.post(
        "/api/v1/auth/register",
        json={
            "username": f"reg_{secrets.token_hex(4)}",
            "password": "Password123!",
            "email": f"{secrets.token_hex(4)}@x.cn",
        },
        headers=h_super,
    )
    assert r_reg.status_code == 403 and r_reg.json()["code"] == "TENANT_QUOTA_EXCEEDED"


def test_config_overrides_and_seal(client):
    h_super = _super_headers(client)
    tid_b, hb, _ = _create_tenant_b(client, h_super)

    # 给 B admin 额外授予内置 lawyer 角色（含 esign:seal 权限；conftest 自动清理 user_roles）
    db = get_session_sync()
    try:
        role = db.query(Role).filter_by(code="lawyer").one()
        u_b = (
            db.execute(select(User).where(User.tenant_id == tid_b).execution_options(skip_tenant_filter=True))
            .scalars()
            .first()
        )
        with tenant_context(tid_b):
            db.add(UserRole(user_id=u_b.id, role_id=role.id))
        db.commit()
    finally:
        db.close()
    # 重新登录使 JWT roles 与权限缓存刷新（权限查询直接读 DB）
    hb_fresh = dict(hb)

    rp = client.patch(
        f"/api/v1/tenants/{tid_b}",
        json={
            "config": {
                "brand_name": "B律所专属品牌",
                "seal_org_name": "B专属律师事务所",
                "seal_no": "1101999999999",
                "model_overrides": {"llm_low_model": "b-low-model"},
                "knowledge_modules": {"rag": False},
            }
        },
        headers=h_super,
    )
    assert rp.status_code == 200, rp.text

    cur_b = client.get("/api/v1/tenants/current", headers=hb_fresh).json()["effective_config"]
    assert cur_b["brand_name"] == "B律所专属品牌"
    assert cur_b["model_overrides"]["llm_low_model"] == "b-low-model"
    assert cur_b["model_overrides"]["llm_high_model"] == get_settings().llm_high_model
    assert cur_b["knowledge_modules"]["rag"] is False and cur_b["knowledge_modules"]["law"] is True

    # 签章接口使用租户级覆盖后的 org_name/seal_no
    seal = client.post("/api/v1/esign/seal/generate", json={}, headers=hb_fresh)
    assert seal.status_code == 200, seal.text
    assert seal.json()["org_name"] == "B专属律师事务所"
    assert seal.json()["seal_no"] == "1101999999999"
    assert seal.json()["legal_effect"] is False

    # 默认租户不受 B 覆盖影响
    cur_def = client.get("/api/v1/tenants/current", headers=h_super).json()["effective_config"]
    assert cur_def["brand_name"] == get_settings().app_name
    assert cur_def["seal_org_name"] == get_settings().seal_org_name

    # 非法配置：模型密钥覆盖键与未知顶层键均 400
    bad1 = client.patch(
        f"/api/v1/tenants/{tid_b}",
        json={"config": {"model_overrides": {"llm_api_key": "sk-leak"}}},
        headers=h_super,
    )
    assert bad1.status_code == 400 and bad1.json()["code"] == "INVALID_TENANT_CONFIG"
    bad2 = client.patch(f"/api/v1/tenants/{tid_b}", json={"config": {"unknown_key": 1}}, headers=h_super)
    assert bad2.status_code == 400

    # 租户内 admin 可查看本租户用量，不可看其他租户
    usage_self = client.get(f"/api/v1/tenants/{tid_b}/usage", headers=hb_fresh)
    assert usage_self.status_code == 200
    assert client.get("/api/v1/tenants/default/usage", headers=hb_fresh).status_code == 403


def test_object_storage_tenant_prefix(client, monkeypatch):
    h_super = _super_headers(client)
    tid_b, hb, _ = _create_tenant_b(client, h_super)
    _, case_b = _make_client_and_case(hb, client, "对象前缀B")

    store: dict[str, bytes] = {}

    def _fake_put(k, d, ct="application/octet-stream"):
        store[k] = d
        return len(d)

    monkeypatch.setattr(minio_store, "put_encrypted", _fake_put)
    monkeypatch.setattr(minio_store, "get_decrypted", lambda k: store[k])

    up = client.post(
        f"/api/v1/cases/{case_b}/documents",
        files={"file": ("contract.txt", b"tenant-b-content", "text/plain")},
        headers=hb,
    )
    assert up.status_code == 200, up.text
    doc_id = up.json()["id"]

    db = get_session_sync()
    try:
        doc = db.get(CaseDocument, doc_id, execution_options={"skip_tenant_filter": True})
        assert doc.object_key.startswith(f"tenants/{tid_b}/")
        assert doc.tenant_id == tid_b
    finally:
        db.close()

    dl = client.get(f"/api/v1/cases/{case_b}/documents/{doc_id}/download", headers=hb)
    assert dl.status_code == 200 and dl.content == b"tenant-b-content"

    # 跨租户下载该文档 → 403/404
    dl_other = client.get(f"/api/v1/cases/{case_b}/documents/{doc_id}/download", headers=h_super)
    # h_super 是 default 租户普通查看（未带 X-Tenant-Id 非 impersonate），同样被过滤
    assert dl_other.status_code in (403, 404)

    # 存量无前缀对象键兼容下载
    db = get_session_sync()
    try:
        doc = db.get(CaseDocument, doc_id, execution_options={"skip_tenant_filter": True})
        legacy_key = f"cases/{case_b}/legacy.txt"
        doc.object_key = legacy_key
        store[legacy_key] = b"legacy-content"
        db.commit()
    finally:
        db.close()
    dl_legacy = client.get(f"/api/v1/cases/{case_b}/documents/{doc_id}/download", headers=hb)
    assert dl_legacy.status_code == 200 and dl_legacy.content == b"legacy-content"

    # 伪造其他租户前缀的对象键被拒绝
    db = get_session_sync()
    try:
        doc = db.get(CaseDocument, doc_id, execution_options={"skip_tenant_filter": True})
        doc.object_key = "tenants/default/forged.txt"
        db.commit()
    finally:
        db.close()
    dl_forged = client.get(f"/api/v1/cases/{case_b}/documents/{doc_id}/download", headers=hb)
    assert dl_forged.status_code == 403 and dl_forged.json()["code"] == "OBJECT_TENANT_MISMATCH"

    with pytest.raises(DomainError):
        minio_store.tenant_scoped_key("tenants/default/x", tid_b)
