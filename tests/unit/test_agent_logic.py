"""Agent 逻辑单元测试（Mock LLM，验证 SPEC 铁律在 Agent 层落地）"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit

from backend.app.agents.base import AgentContext
from backend.app.agents.conflict import ConflictAgent
from backend.app.agents.delivery import DeliveryAgent
from backend.app.agents.fact import FactAgent
from backend.app.agents.governance import GovernanceAgent
from backend.app.agents.intake import IntakeAgent
from backend.app.agents.learning import LearningAgent
from backend.app.agents.qa_gate import QAGateAgent
from backend.app.agents.red_team import RedTeamAgent
from backend.app.agents.triage import TriageAgent


def make_ctx(db, case_id="case_t"):
    return AgentContext(case_id=case_id, trace_id="trc_t", db=db)


def mock_llm(agent, json_response=None, text_response="mock"):
    """注入确定性 Mock LLM（替换 llm_json/llm_complete）"""
    agent.llm_json = lambda prompt, **kw: json_response or {}
    agent.llm_complete = lambda prompt, **kw: {"content": text_response, "meta": {}}
    return agent


class TestIntakeAgent:
    def test_extract_and_missing_info(self, db):
        agent = mock_llm(IntakeAgent(), {
            "case_type": "劳动合同纠纷", "opposing_party": "某科技公司",
            "demands": ["追讨工资"], "facts": "入职三个月未签合同",
            "parties": ["张三", "某科技公司"], "materials": ["工资流水"],
            "missing_info": ["劳动合同解除时间"],
        })
        result = agent.run(
            {"case_id": "case_t", "client_input": {"description": "公司拖欠工资"}},
            make_ctx(db),
        )
        r = result["intake_result"]
        assert r["case_type"] == "劳动合同纠纷"
        assert r["complete"] is False
        assert "劳动合同解除时间" in r["missing_info"]

    def test_complete_when_no_missing(self, db):
        agent = mock_llm(IntakeAgent(), {
            "case_type": "合同纠纷", "opposing_party": "某公司", "demands": ["退款"],
            "facts": "f", "parties": ["a", "b"], "materials": ["m"], "missing_info": [],
        })
        result = agent.run({"case_id": "case_t", "client_input": {"description": "x"}}, make_ctx(db))
        assert result["intake_result"]["complete"] is True


class TestTriageAgent:
    def test_force_manual_criminal(self, db):
        agent = mock_llm(TriageAgent(), {})
        result = agent.run(
            {"case_id": "case_t",
             "intake_result": {"case_type": "刑事辩护", "summary": "涉嫌合同诈骗罪，可能被追究刑事责任", "demands": ["辩护"]}},
            make_ctx(db),
        )
        r = result["triage_result"]
        assert r["force_manual"] is True
        assert r["auto_capable"] is False
        assert "刑事" in r["force_manual_hits"]

    def test_auto_capable_civil(self, db):
        agent = mock_llm(TriageAgent(), {})
        result = agent.run(
            {"case_id": "case_t",
             "intake_result": {"case_type": "合同纠纷", "summary": "对方违约未付款", "demands": ["要求继续履行"]}},
            make_ctx(db),
        )
        r = result["triage_result"]
        assert r["force_manual"] is False
        assert r["auto_capable"] is True
        assert r["risk_level"] == "medium"


class TestFactAgent:
    def test_ungrounded_facts_removed(self, db):
        agent = mock_llm(FactAgent(), {
            "facts": [
                {"id": "F1", "subject": "张三", "action": "入职", "time": "2024-01", "evidence_quote": "入职三个月"},
                {"id": "F2", "subject": "张三", "action": "被拖欠工资", "time": None, "evidence_quote": None},
            ],
            "timeline": [{"time": "2024-01", "event": "入职", "fact_id": "F1"}],
            "contradictions": [],
        })
        result = agent.run(
            {"case_id": "case_t", "client_input": {"description": "入职三个月"},
             "intake_result": {"summary": ""}},
            make_ctx(db),
        )
        r = result["fact_result"]
        assert r["fact_count"] == 1
        assert r["ungrounded_facts_removed"] == ["F2"]  # 无原文出处的事实被剔除


class TestGovernanceAgent:
    def test_blocks_banned_promise_and_leak(self, db):
        agent = GovernanceAgent()
        result = agent.run(
            {"case_id": "case_t",
             "research_result": {"report": "本案保证胜诉，必定胜诉，包胜诉"},
             "draft_result": {"content": "请联系 13800138000"},
             "risk_result": {"risks": []}},
            make_ctx(db),
        )
        r = result["governance_result"]
        assert r["blocked"] is True
        types = {b["type"] for b in r["blocks"]}
        assert "banned_promise" in types
        assert "secret_leak" in types

    def test_pass_clean_content(self, db):
        agent = GovernanceAgent()
        result = agent.run(
            {"case_id": "case_t",
             "research_result": {"report": "依据[1] 民法典第五百七十七条，对方构成违约"},
             "draft_result": {"content": "起诉状草稿【AI辅助生成】"},
             "risk_result": {"risks": [{"name": "x"}]}},
            make_ctx(db),
        )
        assert result["governance_result"]["blocked"] is False


class TestQAGateAgent:
    def _state(self, **overrides):
        base = {
            "case_id": "case_t",
            "triage_result": {"risk_level": "medium", "force_manual": False},
            "intake_result": {"case_type": "合同纠纷", "summary": "s", "demands": [], "materials": []},
            "fact_result": {"facts": [{"id": "F1", "evidence_quote": "q"}], "ungrounded_facts_removed": []},
            "research_result": {
                "report": "依据[1] 构成违约",
                "citations": [{"chunk_id": "kb_1", "chunk_text": "民法典第五百七十七条"}],
                "empty": False,
            },
            "risk_result": {"risks": [{"severity": "high", "name": "r"}], "top_severity": "high"},
            "draft_result": {"content": "草稿【AI辅助生成，仅供内部参考，无法律效力，需执业律师终审确认】", "template_code": "TPL_INDICTMENT"},
            "redteam_result": {"attacks": []},
            "redteam_rounds": 1,
            "ontology_result": {"unmapped": [], "clarification_needed": False},
            "force_manual": False,
        }
        base.update(overrides)
        return base

    def test_all_gates_pass(self, db):
        agent = QAGateAgent()
        result = agent.run(self._state(), make_ctx(db))
        r = result["gate_result"]
        assert r["passed"] is True, f"failed gates: {r['failed_gates']} {[c for c in r['checks'] if not c['passed']]}"

    def test_repealed_citation_fails_gate(self, db):
        from backend.app.knowledge.seed import seed_knowledge

        seed_knowledge(db)
        agent = QAGateAgent()
        state = self._state()
        state["research_result"]["report"] = "依据《中华人民共和国合同法》第一百零七条，对方构成违约[1]"
        result = agent.run(state, make_ctx(db))
        r = result["gate_result"]
        assert r["passed"] is False
        assert "G1" in r["failed_gates"]
        assert result["gate_passed"] is False

    def test_force_manual_with_draft_fails_g8(self, db):
        agent = QAGateAgent()
        result = agent.run(self._state(force_manual=True), make_ctx(db))
        r = result["gate_result"]
        assert "G8" in r["failed_gates"]

    def test_missing_disclaimer_fails_g4(self, db):
        agent = QAGateAgent()
        state = self._state()
        state["draft_result"]["content"] = "没有盖章的草稿"
        result = agent.run(state, make_ctx(db))
        assert "G4" in result["gate_result"]["failed_gates"]


class TestDeliveryAgent:
    def test_delivery_requires_approval(self, db):
        agent = DeliveryAgent()
        state = {
            "case_id": "case_t",
            "gate_result": {"passed": True, "failed_gates": []},
            "lawyer_result": {"action": "awaiting"},
            "draft_result": {"content": "草稿", "doc_type": "indictment"},
        }
        with pytest.raises(ValueError, match="律师未终审通过"):
            agent.run(state, make_ctx(db))

    def test_delivery_requires_gate(self, db):
        agent = DeliveryAgent()
        state = {
            "case_id": "case_t",
            "gate_result": {"passed": False, "failed_gates": ["G1"]},
            "lawyer_result": {"action": "approved"},
            "draft_result": {"content": "草稿", "doc_type": "indictment"},
        }
        with pytest.raises(ValueError, match="质量门禁未通过"):
            agent.run(state, make_ctx(db))

    def test_delivery_success(self, db):
        agent = DeliveryAgent()
        state = {
            "case_id": "case_t",
            "gate_result": {"passed": True, "failed_gates": []},
            "lawyer_result": {"action": "approved", "reviewer_id": "usr_l", "comments": "通过"},
            "draft_result": {"content": "草稿", "doc_type": "indictment", "template_code": "TPL_INDICTMENT"},
        }
        result = agent.run(state, make_ctx(db))
        assert result["delivery_result"]["delivery_id"]
        assert result["delivery_result"]["gate_passed"] is True


class TestLearningAgent:
    def test_no_delivery_no_store(self, db):
        agent = LearningAgent()
        result = agent.run({"case_id": "case_t", "delivery_result": {}}, make_ctx(db))
        assert result["learning_result"]["stored"] is False

    def test_store_desensitized_sample(self, db):
        agent = mock_llm(LearningAgent(), {})
        state = {
            "case_id": "case_t",
            "delivery_result": {"delivery_id": "dlv_1", "items": [{"type": "indictment"}]},
            "intake_result": {"case_type": "合同纠纷", "summary": "客户张三身份证110101199001011234"},
            "fact_result": {"facts": []},
            "risk_result": {"risks": [{"name": "违约风险"}]},
        }
        result = agent.run(state, make_ctx(db))
        r = result["learning_result"]
        assert r["stored"] is True
        assert "110101199001011234" not in str(r)  # 身份证不得出现在样本记录


class TestConflictAgent:
    def test_no_conflict_when_no_client(self, db):
        agent = ConflictAgent()
        result = agent.run(
            {"case_id": "case_t", "intake_result": {"opposing_party": "某陌生公司"}},
            make_ctx(db),
        )
        assert result["conflict_result"]["conflict_hit"] is False

    def test_conflict_when_opposing_is_client(self, db):
        from backend.app.crypto.service import encrypt_field
        from backend.app.models import Client

        db.add(Client(name_encrypted=encrypt_field("被诉科技"), level="secret"))
        db.commit()
        agent = ConflictAgent()
        result = agent.run(
            {"case_id": "case_t", "intake_result": {"opposing_party": "被诉科技有限公司"}},
            make_ctx(db),
        )
        r = result["conflict_result"]
        assert r["conflict_hit"] is True
        assert r["conflicts"][0]["type"] == "opposing_is_client"
