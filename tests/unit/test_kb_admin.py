"""知识运营后台接口单测（T-16 / SPEC KB-02）

覆盖：RBAC 越权、状态机、双人复核、向量一致性、模板版本回滚、
批量导入、变更日志、法规版本链、北大法宝探活/检索预览。
"""

from __future__ import annotations

import secrets
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.unit

from backend.app.db.session import Base, get_session_sync  # noqa: E402
from backend.app.main import create_app  # noqa: E402
from backend.app.models import DocTemplate, KbChunk, Role, User, UserRole  # noqa: E402
from backend.app.rbac.service import seed_rbac  # noqa: E402


@pytest.fixture(scope="module")
def client():
    from backend.app.db.session import engine

    Base.metadata.create_all(engine)
    app = create_app()
    db = get_session_sync()
    try:
        seed_rbac(db)
    finally:
        db.close()
    return TestClient(app, base_url="http://testserver")


@pytest.fixture()
def users(client):
    """editor(admin) / reviewer(managing_partner) / viewer(lawyer)"""
    out = {}
    for username, role_code in (
        ("kb_editor", "admin"),
        ("kb_reviewer", "managing_partner"),
        ("kb_viewer", "lawyer"),
    ):
        r = client.post(
            "/api/v1/auth/register",
            json={"username": username, "password": "Password123!", "email": f"{username}@x.cn"},
        )
        assert r.status_code == 200, r.text
        tokens = r.json()
        db = get_session_sync()
        try:
            u = db.query(User).filter(User.username == username).one()
            role = db.query(Role).filter(Role.code == role_code).one()
            db.add(UserRole(user_id=u.id, role_id=role.id))
            db.commit()
        finally:
            db.close()
        out[username] = tokens
    return out


def _h(tokens):
    def _make():
        return {"Authorization": f"Bearer {tokens['access_token']}", "X-Request-Nonce": secrets.token_hex(12)}

    return _make


def _law_payload(suffix: str = "A") -> dict:
    return {
        "law_name": f"测试中华人民共和国劳动合同法{suffix}",
        "law_code": f"TEST-LABOR-{suffix}",
        "article_no": "第三十九条",
        "content": "劳动者有下列情形之一的，用人单位可以解除劳动合同。",
        "validity": "现行有效",
        "source": "北大法宝",
        "source_url": "https://www.pkulaw.com/lar/abc.html",
        "version": "2012修正",
    }


def _create_law(client, h, suffix="A"):
    r = client.post("/api/v1/admin/kb/laws", json=_law_payload(suffix), headers=h())
    assert r.status_code == 200, r.text
    return r.json()["id"]


class TestKbAccessControl:
    def test_lawyer_cannot_read_kb_admin(self, client, users):
        r = client.get("/api/v1/admin/kb/laws", headers=_h(users["kb_viewer"])())
        assert r.status_code == 403

    def test_managing_partner_cannot_write_draft(self, client, users):
        r = client.post("/api/v1/admin/kb/laws", json=_law_payload("DENY"), headers=_h(users["kb_reviewer"])())
        assert r.status_code == 403


class TestLawLifecycle:
    def test_full_lifecycle_dual_review_and_chunk_validity(self, client, users):
        he = _h(users["kb_editor"])
        hr = _h(users["kb_reviewer"])
        eid = _create_law(client, he, "LIFE")

        # 草稿 → 提交复核
        resp = client.post(f"/api/v1/admin/kb/laws/{eid}/submit", headers=he())
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "pending_review"
        # 非法状态迁移：重复提交
        bad = client.post(f"/api/v1/admin/kb/laws/{eid}/submit", headers=he())
        assert bad.status_code == 400 and bad.json()["code"] == "KB_INVALID_TRANSITION"
        # 双人复核强校验：编辑人不可复核自己的草稿
        self_review = client.post(f"/api/v1/admin/kb/laws/{eid}/review", json={"action": "approve"}, headers=he())
        assert self_review.status_code == 403 and self_review.json()["code"] == "SELF_REVIEW_FORBIDDEN"
        # 复核人通过 → 发布态 + 向量块生效
        ok = client.post(f"/api/v1/admin/kb/laws/{eid}/review", json={"action": "approve"}, headers=hr())
        assert ok.status_code == 200 and ok.json()["status"] == "published"
        db = get_session_sync()
        try:
            chunk = db.query(KbChunk).filter(KbChunk.source_type == "law", KbChunk.source_id == eid).one()
            assert chunk.validity == "effective"
        finally:
            db.close()
        # 已发布不可直接编辑
        imm = client.put(f"/api/v1/admin/kb/laws/{eid}", json=_law_payload("LIFE"), headers=he())
        assert imm.status_code == 400 and imm.json()["code"] == "PUBLISHED_IMMUTABLE"
        # 失效 → 向量块硬过滤标记 repealed
        rep = client.post(f"/api/v1/admin/kb/laws/{eid}/repeal?repealed_by=新法", headers=hr())
        assert rep.status_code == 200 and rep.json()["validity"] == "repealed"
        db = get_session_sync()
        try:
            chunk = db.query(KbChunk).filter(KbChunk.source_type == "law", KbChunk.source_id == eid).one()
            assert chunk.validity == "repealed"
        finally:
            db.close()
        # 变更日志与审计留痕
        changes = client.get(f"/api/v1/admin/kb/changes?entity_type=law&entity_id={eid}", headers=he())
        assert changes.status_code == 200
        actions = {c["action"] for c in changes.json()["items"]}
        assert {"KB_LAW_CREATE", "KB_LAW_SUBMIT", "KB_LAW_APPROVE", "KB_LAW_REPEAL"} <= actions

    def test_reject_returns_to_draft_and_edit(self, client, users):
        he = _h(users["kb_editor"])
        hr = _h(users["kb_reviewer"])
        eid = _create_law(client, he, "REJ")
        client.post(f"/api/v1/admin/kb/laws/{eid}/submit", headers=he())
        rej = client.post(
            f"/api/v1/admin/kb/laws/{eid}/review", json={"action": "reject", "reason": "条文待核"}, headers=hr()
        )
        assert rej.json()["status"] == "draft"
        payload = _law_payload("REJ")
        payload["content"] = "修订后的条文内容"
        assert client.put(f"/api/v1/admin/kb/laws/{eid}", json=payload, headers=he()).status_code == 200
        listed = client.get("/api/v1/admin/kb/laws?status=draft&q=REJ", headers=he()).json()
        assert any(i["id"] == eid and "修订后" in i["content"] for i in listed["items"])

    def test_law_versions_and_list_filter(self, client, users):
        he = _h(users["kb_editor"])
        hr = _h(users["kb_reviewer"])
        eid = _create_law(client, he, "VER")
        r = client.post(
            f"/api/v1/admin/kb/laws/{eid}/versions",
            json={"law_name": "测试中华人民共和国劳动合同法VER", "version_label": "2012修正", "is_current": True},
            headers=hr(),
        )
        assert r.status_code == 200
        assert r.json()["version_label"] == "2012修正"
        v = client.get(f"/api/v1/admin/kb/laws/{eid}/versions", headers=he()).json()
        assert len(v["items"]) == 1 and v["items"][0]["is_current"] is True

    def test_invalid_validity_rejected(self, client, users):
        p = _law_payload("BAD")
        p["validity"] = "unknown-status"
        r = client.post("/api/v1/admin/kb/laws", json=p, headers=_h(users["kb_editor"])())
        assert r.status_code == 400 and r.json()["code"] == "INVALID_VALIDITY"


class TestTemplateVersionsAndRollback:
    @staticmethod
    def _tpl(code: str, body: str) -> dict:
        return {
            "code": code,
            "name": "测试律师函模板",
            "doc_type": "lawyer_letter",
            "body": body,
            "required_fields": '["client_name"]',
        }

    def test_publish_increments_version_and_rollback(self, client, users):
        he = _h(users["kb_editor"])
        hr = _h(users["kb_reviewer"])
        r = client.post(
            "/api/v1/admin/kb/templates", json=self._tpl("TPL_ROLLBACK", "第一版正文 {{client_name}}"), headers=he()
        )
        assert r.status_code == 200, r.text
        tid = r.json()["id"]
        client.post(f"/api/v1/admin/kb/templates/{tid}/submit", headers=he())
        v1 = client.post(f"/api/v1/admin/kb/templates/{tid}/review", json={"action": "approve"}, headers=hr()).json()
        assert v1["version"] == "1.1" and v1["status"] == "published"

        # 新建修订草稿 → 审批发布为 1.2
        r2 = client.post(
            "/api/v1/admin/kb/templates", json=self._tpl("TPL_ROLLBACK", "第二版正文 {{client_name}}"), headers=he()
        )
        assert r2.status_code == 200 and r2.json()["id"] == tid
        client.post(f"/api/v1/admin/kb/templates/{tid}/submit", headers=he())
        v2 = client.post(f"/api/v1/admin/kb/templates/{tid}/review", json={"action": "approve"}, headers=hr()).json()
        assert v2["version"] == "1.2"

        versions = client.get(f"/api/v1/admin/kb/templates/{tid}/versions", headers=he()).json()
        assert {i["version"] for i in versions["items"]} >= {"1.1", "1.2"}

        # 编辑人不可自行回滚（双人复核）
        deny = client.post(f"/api/v1/admin/kb/templates/{tid}/rollback", json={"target_version": "1.1"}, headers=he())
        assert deny.status_code == 403 and deny.json()["code"] == "SELF_REVIEW_FORBIDDEN"

        rb = client.post(f"/api/v1/admin/kb/templates/{tid}/rollback", json={"target_version": "1.1"}, headers=hr())
        assert rb.status_code == 200, rb.text
        assert rb.json()["version"] == "1.3" and "回滚至 1.1" in rb.json()["change_note"]
        db = get_session_sync()
        try:
            obj = db.query(DocTemplate).filter(DocTemplate.id == tid).one()
            assert obj.body.startswith("第一版正文")
            assert obj.status == "published"
        finally:
            db.close()
        # 不存在的历史版本
        missing = client.post(
            f"/api/v1/admin/kb/templates/{tid}/rollback", json={"target_version": "9.9"}, headers=hr()
        )
        assert missing.status_code == 400 and missing.json()["code"] == "KB_VERSION_NOT_FOUND"


class TestPrecedentRuleAndBatch:
    def test_precedent_and_rule_lifecycle(self, client, users):
        he = _h(users["kb_editor"])
        hr = _h(users["kb_reviewer"])
        pre = {
            "case_no": "(2026)京01民终1234号",
            "title": "劳动合同解除争议",
            "court": "北京市第一中级人民法院",
            "summary": "用人单位单方解除需举证合法事由。",
        }
        r = client.post("/api/v1/admin/kb/precedents", json=pre, headers=he())
        assert r.status_code == 200, r.text
        pid = r.json()["id"]
        client.post(f"/api/v1/admin/kb/precedents/{pid}/submit", headers=he())
        assert (
            client.post(f"/api/v1/admin/kb/precedents/{pid}/review", json={"action": "approve"}, headers=hr()).json()[
                "status"
            ]
            == "published"
        )
        assert client.post(f"/api/v1/admin/kb/precedents/{pid}/repeal", headers=hr()).json()["status"] == "deprecated"

        rule = {
            "code": "RISK_KB_TEST_001",
            "name": "试用期约定过长",
            "rule_type": "contract",
            "pattern": "试用期超过六个月",
            "severity": "high",
            "suggestion": "依照劳动合同法第十九条调整试用期上限",
        }
        r = client.post("/api/v1/admin/kb/rules", json=rule, headers=he())
        assert r.status_code == 200, r.text
        rid = r.json()["id"]
        client.post(f"/api/v1/admin/kb/rules/{rid}/submit", headers=he())
        assert (
            client.post(f"/api/v1/admin/kb/rules/{rid}/review", json={"action": "approve"}, headers=hr()).json()[
                "status"
            ]
            == "published"
        )
        db = get_session_sync()
        try:
            chunk = db.query(KbChunk).filter(KbChunk.source_type == "risk_rule", KbChunk.source_id == rid).one()
            assert "试用期约定过长" in chunk.chunk_text
        finally:
            db.close()

    def test_rule_and_template_repeal_and_self_repeal_forbidden(self, client, users):
        he = _h(users["kb_editor"])
        hr = _h(users["kb_reviewer"])
        rule = {
            "code": "RISK_KB_REPEAL_001",
            "name": "待下线规则",
            "rule_type": "contract",
            "pattern": "测试",
            "severity": "low",
            "suggestion": "测试",
        }
        rid = client.post("/api/v1/admin/kb/rules", json=rule, headers=he()).json()["id"]
        client.post(f"/api/v1/admin/kb/rules/{rid}/submit", headers=he())
        client.post(f"/api/v1/admin/kb/rules/{rid}/review", json={"action": "approve"}, headers=hr())
        rep = client.post(f"/api/v1/admin/kb/rules/{rid}/repeal", headers=hr())
        assert rep.status_code == 200 and rep.json()["enabled"] is False

        tpl = {"code": "TPL_REPEAL_TEST", "name": "待停用模板", "doc_type": "other", "body": "正文"}
        tid = client.post("/api/v1/admin/kb/templates", json=tpl, headers=he()).json()["id"]
        client.post(f"/api/v1/admin/kb/templates/{tid}/submit", headers=he())
        client.post(f"/api/v1/admin/kb/templates/{tid}/review", json={"action": "approve"}, headers=hr())
        trep = client.post(f"/api/v1/admin/kb/templates/{tid}/repeal", headers=hr())
        assert trep.status_code == 200 and trep.json()["status"] == "deprecated"

        # 编辑人本人（admin 兼具 kb:review）不得对自己的发布条目执行失效复核
        lid = _create_law(client, he, "SELFREP")
        client.post(f"/api/v1/admin/kb/laws/{lid}/submit", headers=he())
        client.post(f"/api/v1/admin/kb/laws/{lid}/review", json={"action": "approve"}, headers=hr())
        self_rep = client.post(f"/api/v1/admin/kb/laws/{lid}/repeal", headers=he())
        assert self_rep.status_code == 403 and self_rep.json()["code"] == "SELF_REVIEW_FORBIDDEN"

    def test_batch_import_dry_run_and_commit(self, client, users):
        he = _h(users["kb_editor"])
        items = [
            {**_law_payload("IMP1"), "article_no": "第一条"},
            {**_law_payload("IMP2"), "article_no": "第二条"},
            {"law_name": "缺字段"},
        ]
        dry = client.post(
            "/api/v1/admin/kb/import", json={"entity_type": "law", "items": items, "dry_run": True}, headers=he()
        )
        assert dry.status_code == 200 and dry.json()["imported"] == 0 and len(dry.json()["errors"]) == 1
        real = client.post("/api/v1/admin/kb/import", json={"entity_type": "law", "items": items[:2]}, headers=he())
        assert real.status_code == 200 and real.json()["imported"] == 2
        bad_type = client.post("/api/v1/admin/kb/import", json={"entity_type": "nope", "items": []}, headers=he())
        assert bad_type.status_code == 400 and bad_type.json()["code"] == "INVALID_ENTITY_TYPE"

    def test_reindex(self, client, users):
        he = _h(users["kb_editor"])
        hr = _h(users["kb_reviewer"])
        eid = _create_law(client, he, "IDX")
        client.post(f"/api/v1/admin/kb/laws/{eid}/submit", headers=he())
        client.post(f"/api/v1/admin/kb/laws/{eid}/review", json={"action": "approve"}, headers=hr())
        r = client.post("/api/v1/admin/kb/reindex", json={"entity_type": "all", "limit": 50}, headers=hr())
        assert r.status_code == 200 and r.json()["reindexed"] >= 1
        bad = client.post("/api/v1/admin/kb/reindex", json={"entity_type": "template"}, headers=hr())
        assert bad.status_code == 400 and bad.json()["code"] == "INVALID_ENTITY_TYPE"


class TestPkulawEndpoints:
    def test_status_and_search_preview(self, client, users, monkeypatch):
        import backend.app.knowledge.pkulaw_client as mod

        fake = SimpleNamespace(
            enabled=True,
            _url=lambda: "https://apim-gateway.pkulaw.com/mcp-law-agg/mcp",
            get_points_balance=lambda: "925",
            list_tools=lambda: ["get_law_article"] * 28,
            search_law_articles_by_keyword=lambda fulltext, **kw: f"【检索预览】{fulltext}",
        )
        monkeypatch.setattr(mod, "get_pkulaw_client", lambda: fake)
        he = _h(users["kb_editor"])
        st = client.get("/api/v1/admin/kb/pkulaw/status", headers=he())
        assert st.status_code == 200 and st.json()["balance"] == "925" and st.json()["tools"] == 28
        se = client.post("/api/v1/admin/kb/pkulaw/search", json={"fulltext": "劳动合同法"}, headers=he())
        assert se.status_code == 200 and "劳动合同法" in se.json()["text"]
