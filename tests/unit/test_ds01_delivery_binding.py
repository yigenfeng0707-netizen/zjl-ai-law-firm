"""DS-01 终稿哈希唯一真源与 D0-02 编排 approve → 交付 → 客户门户贯通验收测试

测试层说明：
- HTTP 层：真实 FastAPI TestClient（鉴权/RBAC/防重放/异常映射/审计落库）
- 编排层：真实 build_production_graph + MemorySaver checkpoint + 真实 LawyerDeskAgent/DeliveryAgent/CaseOpsAgent
  （仅将上游 LLM 节点替换为确定性 StubAgent，避免外部模型调用；断言全部来自真实 DB / HTTP / 门户）
"""

from __future__ import annotations

import hashlib
import json
import secrets
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.agents import AGENTS
from backend.app.agents.base import BaseAgent
from backend.app.agents.delivery import DeliveryAgent
from backend.app.agents.state import mark_done
from backend.app.audit.service import verify_chain
from backend.app.core.utils import gen_id
from backend.app.crypto.service import encrypt_field
from backend.app.db.session import Base, engine, get_session_sync
from backend.app.main import create_app
from backend.app.models import (
    AgentRun,
    AuditLog,
    Case,
    CaseMember,
    Client,
    ClientPortalAccount,
    DocumentWorkspace,
    Role,
    User,
    UserRole,
)
from backend.app.rbac.service import seed_rbac
from orchestrator.graph import _memory_checkpointer, build_production_graph

pytestmark = pytest.mark.unit

ALL_16_AGENTS = {
    "IntakeAgent",
    "ConflictAgent",
    "TriageAgent",
    "FactAgent",
    "OntologyAgent",
    "ResearchAgent",
    "GovernanceAgent",
    "RiskAgent",
    "DraftAgent",
    "RedTeamAgent",
    "QAGateAgent",
    "LawyerDeskAgent",
    "DeliveryAgent",
    "CaseOpsAgent",
    "FinanceAgent",
    "LearningAgent",
}

DRAFT_CONTENT = "AI起草初稿：请求判令支付货款10万元。\n【AI辅助生成，仅供内部参考，无法律效力，需执业律师终审确认】"
LAWYER_EDITED_CONTENT = (
    "律师修订终稿：请求判令支付货款12万元并承担逾期利息。\n【AI辅助生成，仅供内部参考，无法律效力，需执业律师终审确认】"
)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class _StubAgent(BaseAgent):
    timeout_seconds = 30
    max_retries = 0

    def __init__(self, node: str, name: str, updates: dict):
        self.node = node
        self.name = name
        self._updates = updates

    def input_keys(self):
        return ["case_id"]

    def run(self, state, ctx):
        return {**mark_done(state, self.name), **self._updates}


def _install_stubs(monkeypatch) -> None:
    specs = {
        "intake": ("IntakeAgent", {"intake_result": {"summary": "货款纠纷", "complete": True}}),
        "conflict": ("ConflictAgent", {"conflict_result": {"conflict_hit": False}}),
        "triage": ("TriageAgent", {"triage_result": {"risk_level": "medium", "force_manual": False}}),
        "fact": ("FactAgent", {"fact_result": {"facts": [], "fact_count": 0}}),
        "ontology": ("OntologyAgent", {"ontology_result": {"mapped": {}}}),
        "research": ("ResearchAgent", {"research_result": {"report": "报告", "citations": []}}),
        "governance": ("GovernanceAgent", {"governance_result": {"blocked": False}}),
        "risk": ("RiskAgent", {"risk_result": {"risks": []}}),
        "draft": ("DraftAgent", {"draft_result": {"doc_type": "indictment", "content": DRAFT_CONTENT}}),
        "redteam": ("RedTeamAgent", {"redteam_result": {"round": 1}, "redteam_rounds": 1}),
        "qa_gate": (
            "QAGateAgent",
            {"gate_result": {"passed": True, "failed_gates": [], "checks": []}, "gate_passed": True},
        ),
        "finance": ("FinanceAgent", {"finance_result": {"bill_amount": 0}}),
        "learning": ("LearningAgent", {"learning_result": {"stored": False}}),
    }
    for node, (name, updates) in specs.items():
        monkeypatch.setitem(AGENTS, node, _StubAgent(node, name, updates))


class _GraphEnv:
    def __init__(self, monkeypatch):
        _install_stubs(monkeypatch)
        self.compiled = build_production_graph(checkpointer=_memory_checkpointer())
        self.invoke_calls: list = []
        orig_invoke = self.compiled.invoke

        def _tracked_invoke(*args, **kwargs):
            self.invoke_calls.append((args, kwargs))
            return orig_invoke(*args, **kwargs)

        monkeypatch.setattr(self.compiled, "invoke", _tracked_invoke)
        monkeypatch.setattr("orchestrator.graph.get_compiled_graph", lambda checkpointer=None: self.compiled)

    def run_to_interrupt(self, case_id: str) -> dict:
        config = {"configurable": {"thread_id": f"case-{case_id}"}}
        result = self.compiled.invoke(
            {
                "case_id": case_id,
                "trace_id": gen_id("trc_"),
                "client_input": {"description": "测试货款纠纷委托描述"},
                "agents_done": [],
                "redteam_rounds": 0,
            },
            config=config,
        )
        assert "__interrupt__" in result, f"未在律师终审暂停: {list(result)}"
        self.invoke_calls.clear()
        return result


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
    db = get_session_sync()
    try:
        seed_rbac(db)
    finally:
        db.close()
    with TestClient(app, base_url="http://testserver") as c:
        yield _NonceClient(c)


def _mk_user(client, prefix: str, roles: list[str]) -> tuple[dict, str]:
    uname = f"{prefix}_{secrets.token_hex(4)}"
    r = client.post(
        "/api/v1/auth/register",
        json={"username": uname, "password": "Password123!", "email": f"{uname}@example.cn"},
    )
    assert r.status_code == 200, r.text
    tok = r.json()["access_token"]
    db = get_session_sync()
    try:
        u = db.query(User).filter(User.username == uname).one()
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


def _mk_case(lawyer_id: str) -> tuple[str, str]:
    db = get_session_sync()
    try:
        cl = Client(name_encrypted=encrypt_field(f"客户_{secrets.token_hex(3)}"), level="internal")
        db.add(cl)
        db.flush()
        case = Case(
            case_no=f"ZJL-DS01-{secrets.token_hex(4)}",
            title="货款纠纷交付测试",
            client_id=cl.id,
            level="internal",
            status="lawyer_review",
        )
        db.add(case)
        db.flush()
        db.add(
            CaseMember(
                case_id=case.id,
                user_id=lawyer_id,
                role_in_case="承办律师",
                can_read=True,
                can_write=True,
                can_approve=True,
            )
        )
        db.commit()
        return case.id, cl.id
    finally:
        db.close()


def _bind_portal_user(user_id: str, client_id: str) -> None:
    db = get_session_sync()
    try:
        db.add(ClientPortalAccount(user_id=user_id, client_id=client_id, created_by=user_id))
        db.commit()
    finally:
        db.close()


def _delivery_runs(case_id: str) -> list[dict]:
    db = get_session_sync()
    try:
        rows = db.execute(
            select(AgentRun.result_json).where(
                AgentRun.case_id == case_id,
                AgentRun.agent_name == "DeliveryAgent",
                AgentRun.status == "success",
            )
        ).scalars()
        return [(json.loads(r or "{}").get("delivery_result") or {}) for r in rows]
    finally:
        db.close()


class TestDS01DeliveryBinding:
    def test_01_interrupt_then_approve_portal_visibility_tamper_and_audit(self, client, monkeypatch, db):
        """覆盖 DS-01 断言 1、2、3、5、8 与 D0-02 端到端指标"""
        env = _GraphEnv(monkeypatch)
        h_lawyer, lawyer_id = _mk_user(client, "ds1law", ["lawyer"])
        h_cust, cust_uid = _mk_user(client, "ds1cust", ["client"])
        h_other, other_uid = _mk_user(client, "ds1oth", ["client"])
        case_id, client_id = _mk_case(lawyer_id)
        _, other_client_id = _mk_case(lawyer_id)
        _bind_portal_user(cust_uid, client_id)
        _bind_portal_user(other_uid, other_client_id)

        env.run_to_interrupt(case_id)

        # DS-01 断言 1：暂停时未交付、DeliveryAgent 未成功运行、案件非 delivered
        case = db.get(Case, case_id)
        assert case is not None
        status_val = case.status.value if hasattr(case.status, "value") else str(case.status)
        assert status_val != "delivered"
        assert _delivery_runs(case_id) == []
        assert not (db.get(Case, case_id).delivery_id if hasattr(case, "delivery_id") else None)

        # 律师在文书工作台基于草稿建稿 → 修改为律师终稿 → finalize 绑定 H1
        ws_resp = client.post(
            f"/api/v1/doc-workbench/cases/{case_id}/workspaces",
            json={"title": "起诉状终稿", "doc_type": "indictment", "from_case_draft": True},
            headers=h_lawyer,
        )
        assert ws_resp.status_code == 200, ws_resp.text
        ws_id = ws_resp.json()["id"]
        edit_resp = client.put(
            f"/api/v1/doc-workbench/workspaces/{ws_id}",
            json={"content": LAWYER_EDITED_CONTENT, "base_version": 1, "note": "律师改稿"},
            headers=h_lawyer,
        )
        assert edit_resp.status_code == 200, edit_resp.text
        edited_sha = _sha(LAWYER_EDITED_CONTENT)
        assert edit_resp.json()["content_sha256"] == edited_sha

        fin_resp = client.post(
            f"/api/v1/doc-workbench/workspaces/{ws_id}/finalize",
            json={"base_version": 2, "confirm": True, "comments": "已核对终稿"},
            headers=h_lawyer,
        )
        assert fin_resp.status_code == 200, fin_resp.text
        h1 = fin_resp.json()["final_content_sha256"]
        assert h1 == edited_sha

        # 正常 approve 携带 H1 → 200 交付，交付内容取工作台终稿而非 graph draft_result（H0）
        app_resp = client.post(
            f"/api/v1/workbench/cases/{case_id}/approve",
            json={"action": "approved", "comments": "同意交付", "expected_content_sha256": h1},
            headers=h_lawyer,
        )
        assert app_resp.status_code == 200, app_resp.text
        data = app_resp.json()
        assert data["delivered"] is True
        assert data["delivery_id"]
        assert data["content_sha256"] == h1
        assert data["workspace_id"] == ws_id
        assert data["doc_version_id"]
        assert data["case_status"] == "delivered"
        assert ALL_16_AGENTS.issubset(set(data["agents_done"]))

        db.expire_all()
        case = db.get(Case, case_id)
        assert case is not None
        case_status = case.status.value if hasattr(case.status, "value") else str(case.status)
        assert case_status == "delivered"
        ws = db.get(DocumentWorkspace, ws_id)
        assert ws is not None and ws.status == "finalized" and ws.final_content_sha256 == h1
        dlv_runs = _delivery_runs(case_id)
        assert len(dlv_runs) == 1 and dlv_runs[0]["delivery_id"] == data["delivery_id"]
        assert dlv_runs[0]["items"][0]["content"] == LAWYER_EDITED_CONTENT
        assert dlv_runs[0]["items"][0]["content_sha256"] == h1

        # DS-01 断言 3 / D0-02 ③：客户门户列表与详情可见且哈希一致，并关联 delivery_id
        lst = client.get(f"/api/v1/portal/cases/{case_id}/documents", headers=h_cust)
        assert lst.status_code == 200 and [i["id"] for i in lst.json()["items"]] == [ws_id]
        doc = client.get(f"/api/v1/portal/documents/{ws_id}", headers=h_cust)
        assert doc.status_code == 200, doc.text
        body = doc.json()
        assert body["content"] == LAWYER_EDITED_CONTENT
        assert _sha(body["content"]) == h1 == body["content_sha256"] == ws.final_content_sha256
        assert body["delivery_id"] == data["delivery_id"]

        # D0-02 ④：另一客户账号访问同一文书/案件 → 404
        assert client.get(f"/api/v1/portal/documents/{ws_id}", headers=h_other).status_code == 404
        assert client.get(f"/api/v1/portal/cases/{case_id}/documents", headers=h_other).status_code == 404
        assert client.get(f"/api/v1/portal/cases/{case_id}", headers=h_other).status_code == 404

        # DS-01 断言 5 / D0-02 ⑤：交付后篡改工作稿正文（未同步哈希）→ 门户拒绝返回
        ws_t = db.get(DocumentWorkspace, ws_id)
        ws_t.content = "篡改后的文书正文"
        db.commit()
        assert client.get(f"/api/v1/portal/documents/{ws_id}", headers=h_cust).status_code == 404
        assert client.get(f"/api/v1/portal/cases/{case_id}/documents", headers=h_cust).json()["items"] == []

        # DS-01 断言 8：审计记录齐全且哈希链完整
        actions = set(db.execute(select(AuditLog.action)).scalars())
        assert {"LAWYER_APPROVED", "DELIVERY_FINALIZED", "DOC_WS_FINALIZE"} <= actions
        ok, _, broken = verify_chain(db)
        assert ok is True and broken == []

    def test_02_edit_after_finalize_with_old_hash_rejected_409_no_resume(self, client, monkeypatch, db):
        """DS-01 断言 4：审后改稿再带旧哈希 approve → 409 FINAL_HASH_MISMATCH 且不 resume"""
        env = _GraphEnv(monkeypatch)
        h_lawyer, lawyer_id = _mk_user(client, "ds1old", ["lawyer"])
        case_id, _ = _mk_case(lawyer_id)
        env.run_to_interrupt(case_id)

        ws_resp = client.post(
            f"/api/v1/doc-workbench/cases/{case_id}/workspaces",
            json={"title": "工作稿", "doc_type": "indictment", "content": "V1律师审阅稿"},
            headers=h_lawyer,
        )
        ws_id = ws_resp.json()["id"]
        old_h = ws_resp.json()["content_sha256"]
        fin = client.post(
            f"/api/v1/doc-workbench/workspaces/{ws_id}/finalize",
            json={"base_version": 1, "confirm": True},
            headers=h_lawyer,
        )
        assert fin.status_code == 200

        edit = client.put(
            f"/api/v1/doc-workbench/workspaces/{ws_id}",
            json={"content": "V2审后修改稿（与审批版本不同）", "base_version": 1},
            headers=h_lawyer,
        )
        assert edit.status_code == 200 and edit.json()["version"] == 2

        resp = client.post(
            f"/api/v1/workbench/cases/{case_id}/approve",
            json={"action": "approved", "expected_content_sha256": old_h},
            headers=h_lawyer,
        )
        assert resp.status_code == 409, resp.text
        assert resp.json()["code"] == "FINAL_HASH_MISMATCH"
        assert env.invoke_calls == []  # 未发生 resume
        assert _delivery_runs(case_id) == []
        db.expire_all()
        case = db.get(Case, case_id)
        assert (case.status.value if hasattr(case.status, "value") else str(case.status)) != "delivered"
        denied = (
            db.execute(select(AuditLog).where(AuditLog.action == "LAWYER_APPROVE_REJECTED_HASH_MISMATCH"))
            .scalars()
            .all()
        )
        assert len(denied) >= 1

        # 带当前新哈希则可通过（验证 409 确由哈希不一致触发）
        new_h = edit.json()["content_sha256"]
        ok_resp = client.post(
            f"/api/v1/workbench/cases/{case_id}/approve",
            json={"action": "approved", "expected_content_sha256": new_h},
            headers=h_lawyer,
        )
        assert ok_resp.status_code == 200 and ok_resp.json()["content_sha256"] == new_h

    def test_03_approve_without_workspace_locks_graph_draft_and_nonprod_warning(self, client, monkeypatch, db):
        env = _GraphEnv(monkeypatch)
        h_lawyer, lawyer_id = _mk_user(client, "ds1auto", ["lawyer"])
        h_cust, cust_uid = _mk_user(client, "ds1cust2", ["client"])
        case_id, client_id = _mk_case(lawyer_id)
        _bind_portal_user(cust_uid, client_id)
        env.run_to_interrupt(case_id)

        resp = client.post(
            f"/api/v1/workbench/cases/{case_id}/approve",
            json={"action": "approved", "comments": "按草稿终审"},
            headers=h_lawyer,
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        draft_sha = _sha(DRAFT_CONTENT)
        assert data["delivered"] is True and data["content_sha256"] == draft_sha
        assert data["warnings"] and "expected_content_sha256" in data["warnings"][0]
        ws = db.get(DocumentWorkspace, data["workspace_id"])
        assert ws is not None and ws.status == "finalized" and ws.final_content_sha256 == draft_sha
        assert ws.content == DRAFT_CONTENT

    def test_04_production_requires_expected_hash(self, client, monkeypatch, db):
        from backend.app.api.v1 import workbench as wb

        env = _GraphEnv(monkeypatch)
        h_lawyer, lawyer_id = _mk_user(client, "ds1prod", ["lawyer"])
        case_id, _ = _mk_case(lawyer_id)
        env.run_to_interrupt(case_id)
        monkeypatch.setattr(wb, "get_settings", lambda: SimpleNamespace(is_production=True))

        r1 = client.post(
            f"/api/v1/workbench/cases/{case_id}/approve",
            json={"action": "approved"},
            headers=h_lawyer,
        )
        assert r1.status_code == 400 and r1.json()["code"] == "EXPECTED_HASH_REQUIRED"
        assert env.invoke_calls == []

        h = _sha(DRAFT_CONTENT)
        r2 = client.post(
            f"/api/v1/workbench/cases/{case_id}/approve",
            json={"action": "approved", "expected_content_sha256": h},
            headers=h_lawyer,
        )
        assert r2.status_code == 200 and r2.json()["delivered"] is True and r2.json()["content_sha256"] == h
        assert not r2.json()["warnings"]

    def test_05_reject_flow_and_comments_required(self, client, monkeypatch, db):
        """DS-01 断言 6/7：驳回进人工降级不产 delivery_id；空批注 400 COMMENTS_REQUIRED"""
        env = _GraphEnv(monkeypatch)
        h_lawyer, lawyer_id = _mk_user(client, "ds1rej", ["lawyer"])
        case_id, _ = _mk_case(lawyer_id)
        env.run_to_interrupt(case_id)

        r0 = client.post(
            f"/api/v1/workbench/cases/{case_id}/approve",
            json={"action": "rejected", "comments": "  "},
            headers=h_lawyer,
        )
        assert r0.status_code == 400 and r0.json()["code"] == "COMMENTS_REQUIRED"
        assert env.invoke_calls == []

        r1 = client.post(
            f"/api/v1/workbench/cases/{case_id}/approve",
            json={"action": "rejected", "comments": "事实认定需补充证据后重审"},
            headers=h_lawyer,
        )
        assert r1.status_code == 200, r1.text
        assert r1.json()["delivered"] is False and r1.json()["delivery_id"] is None
        assert r1.json()["case_status"] == "blocked"
        assert _delivery_runs(case_id) == []
        db.expire_all()
        case = db.get(Case, case_id)
        assert (case.status.value if hasattr(case.status, "value") else str(case.status)) == "blocked"
        ok, _, broken = verify_chain(db)
        assert ok is True and broken == []

    def test_06_gate_not_passed_rejects_approve_and_delivery_agent_refuses_wrong_lock(self, client, monkeypatch, db):
        """DS-01 断言 6 + DeliveryAgent 锁定哈希校验：门禁不过不交付，锁哈希不符拒绝交付"""
        from unittest.mock import Mock

        from backend.app.agents.base import AgentContext

        env = _GraphEnv(monkeypatch)
        h_lawyer, lawyer_id = _mk_user(client, "ds1gate", ["lawyer"])
        case_id, _ = _mk_case(lawyer_id)
        env.run_to_interrupt(case_id)

        fake_compiled = Mock()
        fake_compiled.get_state.return_value = SimpleNamespace(
            values={"gate_result": {"passed": False, "failed_gates": ["G4"]}, "draft_result": {"content": "x"}}
        )
        monkeypatch.setattr("orchestrator.graph.get_compiled_graph", lambda checkpointer=None: fake_compiled)
        resp = client.post(
            f"/api/v1/workbench/cases/{case_id}/approve",
            json={"action": "approved"},
            headers=h_lawyer,
        )
        assert resp.status_code == 400 and resp.json()["code"] == "GATE_NOT_PASSED"
        fake_compiled.invoke.assert_not_called()
        assert _delivery_runs(case_id) == []

        # 直接验证 DeliveryAgent：即便状态被伪造，锁定哈希失效也抛错而非回退旧草稿
        db_s = get_session_sync()
        try:
            agent = DeliveryAgent()
            with pytest.raises(ValueError, match="终稿"):
                agent.run(
                    {
                        "case_id": "case_nonexistent",
                        "gate_result": {"passed": True},
                        "lawyer_result": {"action": "approved"},
                        "draft_result": {"content": "旧草稿"},
                        "lawyer_decision": {
                            "workspace_id": "ws_missing",
                            "final_content_sha256": "0" * 64,
                        },
                    },
                    AgentContext(case_id="case_nonexistent", trace_id=gen_id("trc_"), db=db_s),
                )
        finally:
            db_s.rollback()
            db_s.close()
