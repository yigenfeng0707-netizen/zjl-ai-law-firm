"""提示词与模型元数据治理测试（V3.0 R2-09 / LAW-03）"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.unit

from backend.app.agents.base import AgentContext, BaseAgent  # noqa: E402
from backend.app.agents.prompt_registry import (  # noqa: E402
    PROMPT_MANIFEST,
    manifest_digest,
    validate_manifest,
)
from backend.app.core.utils import DomainError  # noqa: E402
from backend.app.models import AgentRun  # noqa: E402


class TestPromptManifest:
    def test_manifest_valid_and_covers_llm_agents(self):
        assert validate_manifest() == []
        expected = {
            "IntakeAgent",
            "FactAgent",
            "TriageAgent",
            "OntologyAgent",
            "RiskAgent",
            "RedTeamAgent",
            "ResearchAgent",
            "DraftAgent",
        }
        assert expected <= set(PROMPT_MANIFEST)
        from backend.app.agents.prompt_registry import get_prompt_by_id
        from backend.app.digital_staff.registry import ROLES

        for role in ROLES.values():
            meta = get_prompt_by_id(role.prompt_id)
            assert meta is not None and meta.version == role.prompt_version
            assert role.workflow_nodes[-1] == "qa_gate"
        assert len(manifest_digest()) == 64

    def test_manifest_json_cli(self, capsys):
        from backend.app.agents import prompt_registry

        assert prompt_registry.main(["--check"]) == 0
        assert "PROMPT_MANIFEST_OK" in capsys.readouterr().out


class TestModelMetaRecording:
    def test_agent_run_records_prompt_version_and_model_call(self, db, monkeypatch):
        import orchestrator.model_router as mr
        from backend.app.agents.triage import TriageAgent

        class FakeRouter:
            def complete(self, prompt, **kwargs):
                return {
                    "content": '{"category":"劳动","risk_level":"low"}',
                    "meta": {"model": "fake-mid", "tier": "mid", "latency_ms": 12.3, "fallback": False, "mock": False},
                }

        monkeypatch.setattr(mr, "get_model_router", lambda: FakeRouter())
        agent = TriageAgent()
        ctx = AgentContext(case_id="case_prompt_gov", trace_id="trc_pg", db=db)
        state = {
            "case_id": "case_prompt_gov",
            "intake_result": {"case_type": "", "demands": ["支付工资"], "summary": "劳动争议"},
            "client_input": {"description": "劳动争议"},
        }
        out = agent.execute(state, ctx)
        assert out["triage_result"]["category"] == "劳动"

        run = (
            db.query(AgentRun)
            .filter(AgentRun.case_id == "case_prompt_gov", AgentRun.agent_name == "TriageAgent")
            .order_by(AgentRun.id.desc())
            .first()
        )
        assert run is not None and run.status == "success"
        meta = json.loads(run.model_meta or "{}")
        assert meta["prompt_id"] == "triage.classify"
        assert meta["prompt_version"] == "1.0"
        assert meta["llm_call_count"] >= 1
        call = meta["llm_calls"][0]
        assert call["model"] == "fake-mid"
        assert call["tier"] == "mid"
        assert call["fallback"] is False
        assert len(call["prompt_sha256"]) == 32

    def test_unregistered_prompt_blocked_in_production(self, monkeypatch):
        class UnregisteredAgent(BaseAgent):
            name = "UnregisteredAgent"

            def run(self, state, ctx):
                return {}

        import backend.app.core.config as config_mod

        monkeypatch.setattr(config_mod, "get_settings", lambda: SimpleNamespace(is_production=True))
        with pytest.raises(DomainError) as ei:
            UnregisteredAgent().llm_complete("测试提示词")
        assert ei.value.code == "PROMPT_VERSION_MISSING"
