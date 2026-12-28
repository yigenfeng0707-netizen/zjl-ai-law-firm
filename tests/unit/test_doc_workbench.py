"""R3-01 文书工作台单元测试：改稿→批注→建议采纳/拒绝→diff→终审绑定哈希→导出 E2E 与越权/冲突"""

from __future__ import annotations

import secrets

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.unit

from backend.app.db.session import Base, engine, get_session_sync  # noqa: E402
from backend.app.main import create_app  # noqa: E402
from backend.app.models import Case, CaseMember, Client, Role, User, UserRole  # noqa: E402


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
    app = create_app()
    from backend.app.rbac.service import seed_rbac

    db = get_session_sync()
    try:
        seed_rbac(db)
    finally:
        db.close()
    with TestClient(app, base_url="http://testserver") as c:
        yield _NonceClient(c)


def _mk_user(client: TestClient, prefix: str, roles: list[str]) -> tuple[dict, str]:
    uname = f"{prefix}_{secrets.token_hex(3)}"
    r = client.post("/api/v1/auth/register", json={"username": uname, "password": "Password123!", "email": f"{uname}@x.cn"})
    assert r.status_code == 200, r.text
    tokens = r.json()
    db = get_session_sync()
    try:
        u = db.query(User).filter(User.username == uname).one()
        db.query(UserRole).where(UserRole.user_id == u.id).delete()
        for rc in roles:
            role = db.query(Role).filter(Role.code == rc).one()
            db.add(UserRole(user_id=u.id, role_id=role.id))
        u.review_status = "approved"
        db.commit()
        uid = u.id
    finally:
        db.close()
    h = {"Authorization": f"Bearer {tokens['access_token']}", "X-Request-Nonce": secrets.token_hex(12)}
    return h, uid


def _mk_case(user_id: str, can_approve: bool = True) -> str:
    db = get_session_sync()
    try:
        c = Client(name_encrypted="enc", level="internal")
        db.add(c)
        db.flush()
        case = Case(
            case_no=f"ZJL-DW-{secrets.token_hex(4)}",
            title="民间借贷文书",
            client_id=c.id,
            level="internal",
        )
        db.add(case)
        db.flush()
        db.add(
            CaseMember(
                case_id=case.id,
                user_id=user_id,
                role_in_case="承办律师",
                can_read=True,
                can_write=True,
                can_approve=can_approve,
            )
        )
        db.commit()
        return case.id
    finally:
        db.close()


class TestDocumentWorkbenchE2E:
    def test_full_flow_and_guards(self, client):
        h_lawyer, lawyer_id = _mk_user(client, "dwlaw", ["lawyer"])
        h_outsider, _ = _mk_user(client, "dwout", ["lawyer"])
        h_admin, _ = _mk_user(client, "dwadm", ["admin"])
        case_id = _mk_case(lawyer_id)
        base = "/api/v1/doc-workbench"

        # 1. 建稿
        text_v1 = "第一条 借款本金为100万元。\n第二条 借款期限一年。"
        r = client.post(f"{base}/cases/{case_id}/workspaces", headers=h_lawyer, json={"title": "借款合同", "content": text_v1})
        assert r.status_code == 200, r.text
        ws = r.json()
        wid = ws["id"]
        assert ws["version"] == 1 and ws["status"] == "draft"

        # 2. 乐观锁冲突
        r = client.put(f"{base}/workspaces/{wid}", headers=h_lawyer, json={"content": text_v1 + "\n测试", "base_version": 99})
        assert r.status_code == 409 and r.json()["code"] == "VERSION_CONFLICT"

        text_v2 = "第一条 借款本金为100万元。\n第二条 借款期限六个月。"
        r = client.put(f"{base}/workspaces/{wid}", headers=h_lawyer, json={"content": text_v2, "base_version": 1, "note": "修改期限"})
        assert r.status_code == 200 and r.json()["version"] == 2

        # 3. 批注（锚定校验 + 解决）
        r = client.post(f"{base}/workspaces/{wid}/annotations", headers=h_lawyer, json={"quote": "不存在的原文", "body": "批注"})
        assert r.status_code == 400 and r.json()["code"] == "ANCHOR_NOT_FOUND"
        r = client.post(
            f"{base}/workspaces/{wid}/annotations",
            headers=h_lawyer,
            json={"quote": "借款期限六个月", "body": "期限需与客户确认", "base_version": 2},
        )
        assert r.status_code == 200
        aid = r.json()["id"]
        r = client.post(f"{base}/annotations/{aid}/status", headers=h_lawyer, json={"status": "resolved"})
        assert r.json()["status"] == "resolved"
        assert client.get(f"{base}/workspaces/{wid}", headers=h_lawyer).json()["open_annotations"] == 0

        # 4. AI 建议采纳/拒绝 + 并发乐观锁
        r = client.post(
            f"{base}/workspaces/{wid}/suggestions",
            headers=h_lawyer,
            json={"anchor_text": "100万元", "suggestion_text": "80万元", "reason": "已付20万", "source": "ai"},
        )
        sid = r.json()["id"]
        # 版本过期的建议采纳 → 409
        r = client.post(f"{base}/suggestions/{sid}/decision", headers=h_lawyer, json={"decision": "accepted", "base_version": 1})
        assert r.status_code == 409
        # 正确版本采纳 → 替换正文并生成 v3
        r = client.post(f"{base}/suggestions/{sid}/decision", headers=h_lawyer, json={"decision": "accepted", "base_version": 2})
        assert r.status_code == 200, r.text
        assert "80万元" in r.json()["content"] and r.json()["version"] == 3
        # 冲突决策 → 409
        r = client.post(f"{base}/suggestions/{sid}/decision", headers=h_lawyer, json={"decision": "rejected", "base_version": 3})
        assert r.status_code == 409

        # 拒绝第二条建议不改正文/版本
        r = client.post(
            f"{base}/workspaces/{wid}/suggestions",
            headers=h_lawyer,
            json={"anchor_text": "六个月", "suggestion_text": "一年", "reason": "备选"},
        )
        sid2 = r.json()["id"]
        r = client.post(f"{base}/suggestions/{sid2}/decision", headers=h_lawyer, json={"decision": "rejected", "base_version": 3})
        assert r.json()["status"] == "rejected" and r.json()["version"] == 3

        # 5. 版本 diff 与历史回看
        r = client.get(f"{base}/workspaces/{wid}/diff?from_version=1&to_version=3", headers=h_lawyer)
        assert r.status_code == 200 and r.json()["added"] >= 1 and r.json()["removed"] >= 1
        v1 = client.get(f"{base}/workspaces/{wid}/versions/1", headers=h_lawyer).json()
        assert "借款期限一年" in v1["content"]

        # 6. 越权拦截（非案件成员律师 403）
        assert client.get(f"{base}/workspaces/{wid}", headers=h_outsider).status_code == 403
        # admin 角色可查看，但无 case:approve 权限点（ADMIN 矩阵无 case:approve）不能终审
        assert client.get(f"{base}/workspaces/{wid}", headers=h_admin).status_code == 200

        # 7. 终审：需二次确认 + 版本哈希绑定
        r = client.post(f"{base}/workspaces/{wid}/finalize", headers=h_lawyer, json={"base_version": 3, "confirm": False})
        assert r.status_code == 400 and r.json()["code"] == "CONFIRM_REQUIRED"
        r = client.post(f"{base}/workspaces/{wid}/finalize", headers=h_lawyer, json={"base_version": 2, "confirm": True})
        assert r.status_code == 409
        r = client.post(f"{base}/workspaces/{wid}/finalize", headers=h_lawyer, json={"base_version": 3, "confirm": True, "comments": "审核通过"})
        assert r.status_code == 200, r.text
        fin = r.json()
        assert fin["status"] == "finalized" and fin["final_binding_valid"] is True
        assert fin["final_content_sha256"] == fin["content_sha256"]

        # 导出已终审版本：AI 标识 + 绑定有效头
        exp = client.get(f"{base}/workspaces/{wid}/export", headers=h_lawyer)
        assert exp.status_code == 200
        assert exp.headers["x-final-binding-valid"] == "true"
        assert exp.headers["x-content-sha256"] == fin["content_sha256"]
        assert "AI辅助生成" in exp.text and "80万元" in exp.text

        # 8. 终审后修改正文 → 终审哈希自动失效，导出标记非终审版本
        r = client.put(
            f"{base}/workspaces/{wid}",
            headers=h_lawyer,
            json={"content": text_v2.replace("80万元", "90万元"), "base_version": 3},
        )
        assert r.status_code == 200 and r.json()["status"] == "draft" and r.json()["final_binding_valid"] is False
        exp2 = client.get(f"{base}/workspaces/{wid}/export", headers=h_lawyer)
        assert exp2.headers["x-final-binding-valid"] == "false"
        # 但导出指定终审历史版本仍保持绑定有效
        v_final = client.get(f"{base}/workspaces/{wid}/export?version_num=3", headers=h_lawyer)
        assert v_final.headers["x-final-binding-valid"] == "true"
