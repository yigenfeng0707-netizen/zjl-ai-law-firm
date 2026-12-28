"""R3-04 客户门户 MVP 单元测试（独立角色/绑定隔离/终审稿哈希/支付记录/越权403-404/审计）"""

from __future__ import annotations

import secrets
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.unit

from backend.app.crypto.service import encrypt_field  # noqa: E402
from backend.app.db.session import Base, engine, get_session_sync  # noqa: E402
from backend.app.main import create_app  # noqa: E402
from backend.app.models import (  # noqa: E402
    AuditLog,
    Case,
    CaseMember,
    Client,
    ClientPortalAccount,
    PaymentOrder,
    Role,
    User,
    UserRole,
)


class _NonceClient:
    def __init__(self, c):
        self._c = c

    def request(self, method, url, **kw):
        h = dict(kw.pop("headers", {}) or {})
        h["X-Request-Nonce"] = secrets.token_hex(12)
        return self._c.request(method, url, headers=h, **kw)

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def post(self, url, **kw):
        return self.request("POST", url, **kw)

    def put(self, url, **kw):
        return self.request("PUT", url, **kw)


@pytest.fixture(scope="module")
def client():
    Base.metadata.create_all(engine)
    from backend.app.rbac.service import seed_rbac

    db = get_session_sync()
    try:
        seed_rbac(db)
    finally:
        db.close()
    app = create_app()
    with TestClient(app, base_url="http://testserver") as c:
        yield _NonceClient(c)


def _register(client: TestClient, prefix: str, roles: list[str]) -> tuple[dict, str]:
    uname = f"{prefix}_{secrets.token_hex(3)}"
    r = client.post(
        "/api/v1/auth/register", json={"username": uname, "password": "Password123!", "email": f"{uname}@x.cn"}
    )
    assert r.status_code == 200, r.text
    tok = r.json()["access_token"]
    db = get_session_sync()
    try:
        u = db.query(User).filter(User.username == uname).one()
        if roles:
            db.query(UserRole).where(UserRole.user_id == u.id).delete()
            for rc in roles:
                role = db.query(Role).filter(Role.code == rc).one()
                db.add(UserRole(user_id=u.id, role_id=role.id))
        u.review_status = "approved" if "lawyer" in roles else None
        db.commit()
        uid = u.id
    finally:
        db.close()
    return {"Authorization": f"Bearer {tok}"}, uid


def _setup_two_clients_with_lawyer(client: TestClient):
    hl, lawyer_id = _register(client, "lawyer", ["lawyer"])
    hc1, client_user1 = _register(client, "custA", ["client"])
    hc2, client_user2 = _register(client, "custB", ["client"])

    db = get_session_sync()
    try:
        cl1 = Client(name_encrypted=encrypt_field("客户甲"), level="secret")
        cl2 = Client(name_encrypted=encrypt_field("客户乙"), level="secret")
        db.add_all([cl1, cl2])
        db.flush()
        c1 = Case(
            case_no=f"ZJL-PA-{secrets.token_hex(3)}", title="甲的合同纠纷", client_id=cl1.id, status="lawyer_review"
        )
        c2 = Case(case_no=f"ZJL-PB-{secrets.token_hex(3)}", title="乙的劳动仲裁", client_id=cl2.id, status="drafting")
        db.add_all([c1, c2])
        db.flush()
        db.add_all(
            [
                CaseMember(
                    case_id=c1.id,
                    user_id=lawyer_id,
                    role_in_case="承办律师",
                    can_read=True,
                    can_write=True,
                    can_approve=True,
                ),
                CaseMember(
                    case_id=c2.id,
                    user_id=lawyer_id,
                    role_in_case="承办律师",
                    can_read=True,
                    can_write=True,
                    can_approve=True,
                ),
            ]
        )
        db.add(
            PaymentOrder(
                order_no=f"PAY-A-{secrets.token_hex(3)}",
                case_id=c1.id,
                client_id=cl1.id,
                subject="律师代理费-甲",
                amount=Decimal("5000.00"),
                status="success",
            )
        )
        db.add(
            PaymentOrder(
                order_no=f"PAY-B-{secrets.token_hex(3)}",
                case_id=c2.id,
                client_id=cl2.id,
                subject="律师代理费-乙",
                amount=Decimal("3000.00"),
                status="pending",
            )
        )
        db.commit()
        ids = (cl1.id, cl2.id, c1.id, c2.id, client_user1, client_user2)
    finally:
        db.close()

    r1 = client.post("/api/v1/portal/accounts/bind", headers=hl, json={"client_id": ids[0], "user_id": ids[4]})
    assert r1.status_code == 200, r1.text
    r2 = client.post("/api/v1/portal/accounts/bind", headers=hl, json={"client_id": ids[1], "user_id": ids[5]})
    assert r2.status_code == 200, r2.text
    return hl, hc1, hc2, lawyer_id, ids


class TestClientPortal:
    def test_bind_permission_and_client_role_check(self, client):
        hl, _, _, lawyer_id, ids = _setup_two_clients_with_lawyer(client)
        hc_other, _ = _register(client, "custC", ["client"])
        # 非客户角色不可绑定到客户档案
        assert (
            client.post(
                "/api/v1/portal/accounts/bind", headers=hl, json={"client_id": ids[0], "user_id": lawyer_id}
            ).status_code
            == 400
        )
        # 客户自己不能调用绑定接口（无 client:write）
        assert (
            client.post(
                "/api/v1/portal/accounts/bind", headers=hc_other, json={"client_id": ids[1], "user_id": ids[5]}
            ).status_code
            == 403
        )
        # 律师角色没有 portal:access，不能访问客户端口
        assert client.get("/api/v1/portal/cases", headers=hl).status_code == 403

    def test_isolation_finalized_docs_payments_and_audit(self, client):
        hl, hc1, hc2, lawyer_id, ids = _setup_two_clients_with_lawyer(client)
        cl1, cl2, c1, c2, u1, u2 = ids

        # 草稿 + 将终审文书各一份
        ws_draft = client.post(
            f"/api/v1/doc-workbench/cases/{c1}/workspaces",
            headers=hl,
            json={"title": "起诉状内部草稿", "content": "未终审草稿内容"},
        ).json()
        ws_final = client.post(
            f"/api/v1/doc-workbench/cases/{c1}/workspaces",
            headers=hl,
            json={"title": "民事起诉状", "content": "终审起诉状正文"},
        ).json()
        fin = client.post(
            f"/api/v1/doc-workbench/workspaces/{ws_final['id']}/finalize",
            headers=hl,
            json={"confirm": True, "base_version": 1},
        )
        assert fin.status_code == 200, fin.text

        # 客户甲只见甲案件
        mine = client.get("/api/v1/portal/cases", headers=hc1).json()
        assert mine["bound"] is True and [x["case_id"] for x in mine["items"]] == [c1]
        prog = client.get(f"/api/v1/portal/cases/{c1}", headers=hc1)
        assert prog.status_code == 200
        assert any(m["state"] == "current" and m["status"] == "lawyer_review" for m in prog.json()["milestones"])
        assert "content" not in prog.json() and "description" not in prog.json()

        # 越权访问乙案件与内部案件/工作台接口：404 或 403
        assert client.get(f"/api/v1/portal/cases/{c2}", headers=hc1).status_code == 404
        assert client.get(f"/api/v1/portal/cases/{c2}/documents", headers=hc1).status_code == 404
        assert client.get(f"/api/v1/portal/payments?case_id={c2}", headers=hc1).status_code == 404
        assert client.get(f"/api/v1/cases/{c1}/documents", headers=hc1).status_code == 403
        assert client.get(f"/api/v1/workbench/cases/{c1}", headers=hc1).status_code == 403
        assert client.get(f"/api/v1/doc-workbench/cases/{c1}/workspaces", headers=hc1).status_code == 403

        # 草稿不出现在客户门户；终审文书可查看/下载
        docs = client.get(f"/api/v1/portal/cases/{c1}/documents", headers=hc1).json()["items"]
        assert [d["id"] for d in docs] == [ws_final["id"]]
        assert client.get(f"/api/v1/portal/documents/{ws_draft['id']}", headers=hc1).status_code == 404
        view = client.get(f"/api/v1/portal/documents/{ws_final['id']}", headers=hc1)
        assert view.status_code == 200 and view.json()["content"] == "终审起诉状正文"
        dl = client.get(f"/api/v1/portal/documents/{ws_final['id']}/download", headers=hc1)
        assert dl.status_code == 200 and "终审起诉状正文" in dl.text
        assert dl.headers.get("x-final-binding-valid") == "true"

        # 终审后再修改 → 哈希绑定失效，客户立即不可见
        upd = client.put(
            f"/api/v1/doc-workbench/workspaces/{ws_final['id']}",
            headers=hl,
            json={"content": "终审后再次修改的正文", "base_version": 1},
        )
        assert upd.status_code == 200, upd.text
        docs_after = client.get(f"/api/v1/portal/cases/{c1}/documents", headers=hc1).json()["items"]
        assert docs_after == []
        assert client.get(f"/api/v1/portal/documents/{ws_final['id']}", headers=hc1).status_code == 404

        # 支付记录隔离
        pays = client.get("/api/v1/portal/payments", headers=hc1).json()["items"]
        assert len(pays) == 1 and pays[0]["subject"] == "律师代理费-甲"

        # 审计留痕断言
        db = get_session_sync()
        try:
            actions = {a.action for a in db.query(AuditLog).filter(AuditLog.actor_id == u1).all()}
        finally:
            db.close()
        assert {"PORTAL_CASE_VIEW", "PORTAL_DOC_DOWNLOAD", "PORTAL_CASE_ACCESS_DENIED"} <= actions

        # 客户乙只能看乙案件；解绑后客户甲立即失去可见性
        mine_b = client.get("/api/v1/portal/cases", headers=hc2).json()["items"]
        assert [x["case_id"] for x in mine_b] == [c2]
        assert (
            client.post(
                "/api/v1/portal/accounts/unbind", headers=hl, json={"client_id": cl1, "user_id": u1}
            ).status_code
            == 200
        )
        mine_after = client.get("/api/v1/portal/cases", headers=hc1).json()
        assert mine_after["bound"] is False and mine_after["items"] == []
        db = get_session_sync()
        try:
            assert db.query(ClientPortalAccount).count() == 1
        finally:
            db.close()
