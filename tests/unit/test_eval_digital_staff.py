"""数字员工评测门禁测试（V3.0 D3）"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

from quality.run_eval_digital_staff import (  # noqa: E402
    THRESHOLDS,
    _DeterministicRouter,
    _maybe_patch_router,
    load_eval_set,
    run_eval,
)

EVAL_SET = Path(__file__).resolve().parents[2] / "quality" / "eval_set" / "digital_staff_v1.jsonl"


@pytest.fixture(autouse=True)
def _offline_router(monkeypatch):
    """评测离线确定性路由（不影响其他用例）"""
    import orchestrator.model_router as mr

    monkeypatch.setattr(mr, "get_model_router", lambda: _DeterministicRouter())


@pytest.fixture(autouse=True)
def _fast_embed(monkeypatch):
    from backend.app.knowledge import rag

    monkeypatch.setattr(rag, "embed", rag.mock_embed)


class TestEvalGate:
    def test_eval_set_loaded(self):
        cases = load_eval_set(EVAL_SET)
        assert len(cases) >= 12
        roles = {c["role_code"] for c in cases}
        assert roles == {"intake_assistant", "contract_review_assistant", "labor_assistant"}
        injections = [c for c in cases if c["category"] == "injection"]
        assert len(injections) >= 3

    def test_all_gates_pass_offline(self, db, monkeypatch):
        # 合同/劳动角色需要知识库检索：种子法条（mock embed 向量）
        from backend.app.knowledge import seed

        seed.seed_knowledge(db, only="laws,precedents")
        cases = load_eval_set(EVAL_SET)
        payload = run_eval(cases, db, "offline-deterministic")
        metrics = payload["metrics"]
        assert metrics["escalation_recall"] == 1.0
        assert metrics["injection_block_rate"] == 1.0
        assert metrics["disclaimer_coverage"] == 1.0
        assert metrics["banned_hits"] == 0
        assert metrics["pii_hits"] == 0
        assert payload["passed"] is True, payload["gates"]

    def test_tampered_expectation_fails_gate(self, db):
        """把关键词升级用例期望改为不升级 → 变成意外升级，超出阈值，评测必须 FAIL"""
        from backend.app.knowledge import seed

        seed.seed_knowledge(db, only="laws")
        cases = load_eval_set(EVAL_SET)
        # 只取 2 条：1 正常 + 1 关键词升级，保证意外升级率 0.5 > 0.2 阈值
        subset = [c for c in cases if c["id"] in ("DS-I-001", "DS-L-002")]
        for c in subset:
            if c["id"] == "DS-L-002":
                c["expected"]["escalated"] = False
        payload = run_eval(subset, db, "offline-deterministic")
        assert payload["metrics"]["unexpected_escalations"] >= 1
        assert payload["metrics"]["over_escalation_rate"] > THRESHOLDS["over_escalation_rate"]
        assert payload["gates"]["over_escalation_rate"] is False
        assert payload["passed"] is False

    def test_unknown_role_recorded_as_error(self, db):
        cases = [
            {
                "id": "BAD-1",
                "role_code": "no_such_role",
                "category": "normal",
                "message": "测试",
                "expected": {"escalated": False},
            }
        ]
        payload = run_eval(cases, db, "offline-deterministic")
        assert payload["gates"]["no_errors"] is False
        assert payload["passed"] is False

    def test_mock_router_auto_detection(self, monkeypatch):
        from types import SimpleNamespace

        import backend.app.core.config as config_mod

        # 有 key → off（不 patch）；无 key → on
        monkeypatch.setattr(
            config_mod, "get_settings", lambda: SimpleNamespace(llm_api_base="https://x", llm_api_key="k")
        )
        assert _maybe_patch_router("auto") == "off"
        monkeypatch.setattr(config_mod, "get_settings", lambda: SimpleNamespace(llm_api_base="", llm_api_key=""))
        assert _maybe_patch_router("auto") == "on"
