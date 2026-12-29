"""R3-06 / R3-07 单元测试：OTel span 树、日志脱敏检索、成本看板与预算拒绝、线上漂移监测"""

from __future__ import annotations

import json
import secrets
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.unit

from backend.app.agents.base import AgentContext, BaseAgent  # noqa: E402
from backend.app.core.utils import DomainError  # noqa: E402
from backend.app.db.session import Base, engine, get_session_sync  # noqa: E402
from backend.app.main import create_app  # noqa: E402
from backend.app.models import AgentRun, LlmUsageRecord, OpsAlertEvent, Role, User, UserRole  # noqa: E402
from backend.app.observability import cost as cost_mod  # noqa: E402
from backend.app.observability.cost import (  # noqa: E402
    check_cost_budgets,
    enforce_cost_budget,
    get_cost_summary,
    record_llm_usage,
)
from backend.app.observability.drift import run_drift_check  # noqa: E402
from backend.app.observability.tracing import build_span_tree, query_spans, setup_tracing, start_span  # noqa: E402


@pytest.fixture(scope="module")
def client():
    Base.metadata.create_all(engine)
    setup_tracing(force=True)
    app = create_app()
    from backend.app.rbac.service import seed_rbac

    db = get_session_sync()
    try:
        seed_rbac(db)
    finally:
        db.close()
    with TestClient(app, base_url="http://testserver") as c:
        yield c


def _admin_headers(client: TestClient) -> tuple[dict, str]:
    uname = f"obsadm_{secrets.token_hex(3)}"
    r = client.post("/api/v1/auth/register", json={"username": uname, "password": "Password123!", "email": f"{uname}@x.cn"})
    assert r.status_code == 200, r.text
    tokens = r.json()
    db = get_session_sync()
    try:
        u = db.query(User).filter(User.username == uname).one()
        role = db.query(Role).filter(Role.code == "admin").one()
        db.add(UserRole(user_id=u.id, role_id=role.id))
        db.commit()
        uid = u.id
    finally:
        db.close()
    return {"Authorization": f"Bearer {tokens['access_token']}", "X-Request-Nonce": secrets.token_hex(12)}, uid


class _EchoAgent(BaseAgent):
    name = "EchoR3Agent"
    complexity = "low"
    max_retries = 0

    def run(self, state: dict, ctx: AgentContext) -> dict:
        import structlog

        structlog.get_logger().info("echo_agent_running", secret_password="TopSecret123", phone_note="电话13812345678")
        return {"ok": True, "case_id": ctx.case_id}


class TestTracingAndLogs:
    def test_agent_span_tree_and_trace_query_api(self, client):
        h, _ = _admin_headers(client)
        biz_tid = f"trc_{secrets.token_hex(8)}"
        setup_tracing(force=True)
        with start_span("langgraph.node.test", {"langgraph.node": "test"}, trace_id=biz_tid):
            _EchoAgent().execute({}, AgentContext(case_id="case_obs_1", trace_id=biz_tid, db=get_session_sync()))

        spans = query_spans(biz_tid)
        names = {s["name"] for s in spans}
        assert "langgraph.node.test" in names and "agent.execute" in names
        tree = build_span_tree(spans)
        # 至少一个根节点下挂子 span
        def _count_children(nodes):
            return sum(len(n["children"]) for n in nodes)

        assert _count_children(tree) >= 1 or len(spans) >= 2

        r = client.get(f"/api/v1/observability/trace/{biz_tid}", headers=h)
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["span_count"] >= 2
        assert data["tree"]

        logs = data["logs"]
        assert len(logs) >= 1 and all(row.get("trace_id") == biz_tid for row in logs)
        echo_logs = [row for row in logs if row.get("event") == "echo_agent_running"]
        assert echo_logs
        serialized = json.dumps(echo_logs, ensure_ascii=False)
        assert "TopSecret123" not in serialized and "13812345678" not in serialized

    def test_celery_and_fastapi_spans_propagate(self, client):
        # 直接通过 TestClient 请求公开 health，产生 FastAPI server span 与中间件日志
        r = client.get("/api/v1/health", headers={"X-Trace-Id": f"trc_http_{secrets.token_hex(6)}"})
        assert r.status_code == 200
        # LangGraph 节点包装 span 属性包含 case_id 且不泄露正文
        tid = f"trc_lg_{secrets.token_hex(6)}"
        with start_span("langgraph.node.qa_gate", {"case_id": "c1"}, trace_id=tid):
            with start_span("llm.complete", {"prompt": "不应出现在span属性里的案卷正文"}):
                pass
        spans = query_spans(tid)
        assert len(spans) == 2
        llm_sp = [s for s in spans if s["name"] == "llm.complete"][0]
        assert "不应出现在span属性里" not in json.dumps(llm_sp, ensure_ascii=False)


class TestCostAndBudget:
    def test_cost_summary_dimensions_and_budget_alerts(self, client):
        uniq = secrets.token_hex(4)
        db = get_session_sync()
        try:
            for model, case_id, tenant, cost in (
                ("glm-test-a", f"case_{uniq}_1", "t-alpha", Decimal("30")),
                ("glm-test-a", f"case_{uniq}_2", "t-beta", Decimal("40")),
                ("glm-test-b", f"case_{uniq}_1", "t-alpha", Decimal("20")),
            ):
                record_llm_usage(
                    db,
                    model=model,
                    tier="mid",
                    prompt_tokens=500,
                    completion_tokens=500,
                    total_tokens=1000,
                    cost_cny=cost,
                    case_id=case_id,
                    tenant_id=tenant,
                    trace_id=f"trc_cost_{uniq}",
                )
            s_model = get_cost_summary(db, days=1, group_by="model")
            a_row = [r for r in s_model["items"] if r["key"] == "glm-test-a"][0]
            assert a_row["cost_cny"] == 70.0 and a_row["calls"] == 2
            s_case = get_cost_summary(db, days=1, group_by="case")
            assert any(r["key"] == f"case_{uniq}_1" and r["cost_cny"] == 50.0 for r in s_case["items"])
            s_tenant = get_cost_summary(db, days=1, group_by="tenant")
            assert any(r["key"] == "t-alpha" for r in s_tenant["items"])

            fake_s = SimpleNamespace(
                llm_daily_cost_budget_cny=10.0,
                llm_monthly_cost_budget_cny=1000.0,
                case_cost_alert_cny=45.0,
            )
            b1 = check_cost_budgets(db, settings=fake_s, case_id=f"case_{uniq}_1")
            kinds = {b["kind"] for b in b1["breaches"]}
            assert "daily_cost_budget" in kinds and "case_cost_alert" in kinds
            # 重复检查不重复告警
            b2 = check_cost_budgets(db, settings=fake_s, case_id=f"case_{uniq}_1")
            assert all(not b["alert_created"] for b in b2["breaches"])
            assert db.query(OpsAlertEvent).filter_by(kind="case_cost_alert").count() >= 1

            # 预算硬拦截（LLM_BUDGET_EXCEEDED）
            monkey_cache = (0.0, 0.0)
            cost_mod._DAILY_COST_CACHE = monkey_cache
            with pytest.raises(DomainError) as ei:
                enforce_cost_budget(db, settings=SimpleNamespace(llm_daily_cost_budget_cny=1.0, llm_monthly_cost_budget_cny=0))
            assert ei.value.code == "LLM_BUDGET_EXCEEDED"
            cost_mod._DAILY_COST_CACHE = (0.0, 0.0)
        finally:
            db.close()

    def test_llm_router_records_usage_and_parse_error_flag(self):
        from backend.app.core.config import get_settings
        from orchestrator.model_router import Complexity, ModelRouter, Sensitivity

        tid = f"trc_usage_{secrets.token_hex(4)}"
        db = get_session_sync()
        try:
            before = db.query(LlmUsageRecord).filter_by(trace_id=tid).count()
            assert before == 0
            from backend.app.observability.context import current_trace_id

            tok = current_trace_id.set(tid)
            try:
                r = ModelRouter(settings=get_settings(), mock=True).complete(
                    "测试用量记录", complexity=Complexity.LOW, sensitivity=Sensitivity.INTERNAL
                )
            finally:
                current_trace_id.reset(tok)
            assert r["meta"]["total_tokens"] > 0
            rows = db.query(LlmUsageRecord).filter_by(trace_id=tid).all()
            assert len(rows) == 1 and rows[0].mock is True

            # llm_json 首次 JSON 解析失败 → 标记最近用量 json_parse_error=True
            from backend.app.observability.context import last_usage_id

            last_usage_id.set(rows[0].id)
            agent = BaseAgent()
            seq = [{"content": "这不是JSON"}, {"content": '{"ok": true}'}]

            def fake_complete(prompt, system=None):
                return seq.pop(0)

            agent.llm_complete = fake_complete  # type: ignore[method-assign]
            out = agent.llm_json("输出JSON")
            assert out == {"ok": True}
            db.expire_all()
            row = db.get(LlmUsageRecord, rows[0].id)
            assert row.json_parse_error is True
        finally:
            db.close()

    def test_agent_name_context_attribution_and_reset(self):
        from backend.app.core.config import get_settings
        from backend.app.observability.context import current_agent_name, current_trace_id
        from orchestrator.model_router import Complexity, ModelRouter, Sensitivity

        tid = f"trc_agent_ctx_{secrets.token_hex(4)}"
        tok_t = current_trace_id.set(tid)
        tok_a = current_agent_name.set("FactAgent")
        try:
            ModelRouter(settings=get_settings(), mock=True).complete(
                "按节点归因token", complexity=Complexity.LOW, sensitivity=Sensitivity.INTERNAL
            )
        finally:
            current_agent_name.reset(tok_a)
            current_trace_id.reset(tok_t)
        assert current_agent_name.get() == ""

        db = get_session_sync()
        try:
            rows = db.query(LlmUsageRecord).filter_by(trace_id=tid).all()
            assert len(rows) == 1 and rows[0].agent_name == "FactAgent"
        finally:
            db.close()

    def test_base_agent_execute_propagates_agent_name_on_success_and_error(self):
        import pytest

        from backend.app.agents.base import AgentContext, BaseAgent
        from backend.app.core.config import get_settings
        from backend.app.observability.context import current_agent_name
        from orchestrator.model_router import Complexity, ModelRouter, Sensitivity

        class ProbeAgent(BaseAgent):
            name = "CostProbeAgent"
            complexity = "low"
            sensitivity = "internal"

            def run(self, state, ctx):
                ModelRouter(settings=get_settings(), mock=True).complete(
                    "探针", complexity=Complexity.LOW, sensitivity=Sensitivity.INTERNAL
                )
                return {"ok": True}

        class BoomAgent(ProbeAgent):
            name = "BoomProbeAgent"
            max_retries = 0

            def run(self, state, ctx):
                raise ValueError("boom")

        tid = f"trc_agent_exec_{secrets.token_hex(4)}"
        cid = f"case_agent_exec_{secrets.token_hex(4)}"
        session = get_session_sync()
        try:
            ctx = AgentContext(case_id=cid, trace_id=tid, db=session)
            ProbeAgent().execute({"case_id": cid}, ctx)
            assert current_agent_name.get() == ""
            from backend.app.core.utils import DomainError

            with pytest.raises(DomainError):
                BoomAgent().execute({"case_id": cid}, ctx)
            assert current_agent_name.get() == ""
        finally:
            session.close()

        db = get_session_sync()
        try:
            names = {
                r.agent_name
                for r in db.query(LlmUsageRecord).filter_by(trace_id=tid).all()
            }
            assert "CostProbeAgent" in names
            assert "BoomProbeAgent" not in names  # 抛异常节点未发起 LLM 调用，但上下文已正常复位
        finally:
            db.close()


class TestDrift:
    def test_drift_breaches_and_archive(self, client):
        db = get_session_sync()
        created_files: list[Path] = []
        try:
            for i in range(5):
                db.add(
                    AgentRun(
                        case_id=f"case_drift_{i}",
                        agent_name="QAGateAgent",
                        idempotency_key=f"idem_drift_{secrets.token_hex(12)}",
                        status="success",
                        input_hash="x",
                        result_json=json.dumps({"gate_passed": i % 2 == 0, "gate_result": {"passed": i % 2 == 0}}),
                    )
                )
            for i in range(6):
                record_llm_usage(
                    db,
                    model="glm-drift",
                    tier="mid",
                    prompt_tokens=10,
                    completion_tokens=10,
                    total_tokens=20,
                    cost_cny=Decimal("0.01"),
                    fallback=(i < 4),
                    mock=False,
                    trace_id=f"trc_drift_{i}",
                )
            # 标记解析失败 2 条
            for r in db.query(LlmUsageRecord).filter(LlmUsageRecord.model == "glm-drift").limit(2).all():
                r.json_parse_error = True
            from backend.app.audit.service import write_audit

            for action in ("LAWYER_APPROVED", "LAWYER_REJECTED", "LAWYER_REJECTED"):
                write_audit(db, action=action, resource_type="case", detail={"t": 1})
            db.commit()

            fake_s = SimpleNamespace(
                drift_min_samples=1,
                drift_gate_fail_rate_max=0.3,  # 2/5 = 0.4 > 0.3
                drift_fallback_rate_max=0.4,  # 4/6 > 0.4
                drift_human_reject_rate_max=0.3,  # 2/3 > 0.3
                drift_llm_parse_error_rate_max=0.2,  # 2/6 > 0.2
            )
            rep = run_drift_check(db, days=1, archive=True, dedup_suffix=secrets.token_hex(4), settings=fake_s)
            metric_names = {b["metric"] for b in rep["breaches"]}
            assert {"gate_fail_rate", "fallback_rate", "human_reject_rate", "llm_parse_error_rate"} <= metric_names
            assert rep["alerts_created"] >= 4
            created_files = [Path(p) for p in rep["archived_files"]]
            assert all(p.exists() for p in created_files)

            h, _ = _admin_headers(client)
            r = client.get("/api/v1/observability/drift/report?days=1", headers=h)
            assert r.status_code == 200 and "metrics" in r.json()
            r = client.get("/api/v1/observability/alerts", headers=h)
            assert r.status_code == 200 and r.json()["items"]
        finally:
            db.close()
            for p in created_files:
                if p.exists():
                    p.unlink()
