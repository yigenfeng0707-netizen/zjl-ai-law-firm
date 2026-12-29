"""生产主图编排测试（16 Agent 状态机 / 律师终审 interrupt / 降级人工 / 门禁重试）

用确定性 Stub Agent 替换注册表中的 Agent，验证编排逻辑本身；
Agent 内部逻辑由 test_agent_logic.py 覆盖。
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit

from langgraph.types import Command

from backend.app.agents import AGENTS
from backend.app.agents.base import BaseAgent
from orchestrator.graph import build_production_graph


class StubAgent(BaseAgent):
    """确定性桩 Agent：返回固定状态增量"""

    def __init__(self, name: str, updates: dict, fail: bool = False):
        self.name = name
        self._updates = updates
        self._fail = fail
        self.timeout_seconds = 30
        self.max_retries = 0
        self.complexity = "low"

    def input_keys(self):
        return ["case_id"]

    def run(self, state, ctx):
        if self._fail:
            raise RuntimeError("stub failure")
        from backend.app.agents.state import mark_done

        return {**mark_done(state, self.name), **self._updates}


DISCLAIMER_TEXT = "【AI辅助生成，仅供内部参考，无法律效力，需执业律师终审确认】"


def happy_stubs() -> dict[str, StubAgent]:
    """全链路通过的门禁数据"""
    return {
        "intake": StubAgent("IntakeAgent", {
            "intake_result": {"summary": "s", "case_type": "合同纠纷", "opposing_party": "某公司",
                              "parties": ["张三", "某公司"], "demands": ["履约"], "materials": [],
                              "missing_info": [], "complete": True, "done": True},
        }),
        "conflict": StubAgent("ConflictAgent", {
            "conflict_result": {"conflict_hit": False, "conflicts": [], "done": True},
        }),
        "triage": StubAgent("TriageAgent", {
            "triage_result": {"category": "民事", "risk_level": "medium", "force_manual": False,
                              "auto_capable": True, "done": True},
        }),
        "fact": StubAgent("FactAgent", {
            "fact_result": {"facts": [{"id": "F1", "evidence_quote": "q", "action": "a"}],
                            "timeline": [], "contradictions": [], "ungrounded_facts_removed": [],
                            "fact_count": 1, "done": True},
        }),
        "ontology": StubAgent("OntologyAgent", {
            "ontology_result": {"mapped": {}, "unmapped": [], "clarification_needed": False, "done": True},
        }),
        "research": StubAgent("ResearchAgent", {
            "research_result": {"report": "依据[1] 构成违约",
                                "citations": [{"chunk_id": "kb_1", "chunk_text": "x", "source_type": "law",
                                               "source_id": "law_1"}],
                                "citation_violations": [], "empty": False, "done": True},
        }),
        "risk": StubAgent("RiskAgent", {
            "risk_result": {"risks": [{"severity": "high", "name": "r"}], "top_severity": "high",
                            "rule_hit_count": 1, "llm_risk_count": 0, "done": True},
        }),
        "draft": StubAgent("DraftAgent", {
            "draft_result": {"doc_type": "indictment", "template_code": "TPL_INDICTMENT",
                             "content": f"起诉状草稿\n\n{DISCLAIMER_TEXT}", "disclaimer": True, "done": True},
        }),
        "redteam": StubAgent("RedTeamAgent", {
            "redteam_result": {"attacks": [], "missing_evidence": [], "round": 1, "done": True},
            "redteam_rounds": 1,
        }),
        "governance": StubAgent("GovernanceAgent", {
            "governance_result": {"blocked": False, "blocks": [], "done": True},
        }),
    }


@pytest.fixture
def graph(db):
    """内存 checkpoint 的生产主图（Agent 由各测试注入）"""
    from orchestrator.graph import _memory_checkpointer

    return build_production_graph(checkpointer=_memory_checkpointer())


def _invoke(graph, state, thread_id="t1"):
    return graph.invoke(state, config={"configurable": {"thread_id": thread_id}})


class TestHappyPath:
    def test_full_pipeline_to_lawyer_interrupt(self, graph, monkeypatch, db):
        for node, stub in happy_stubs().items():
            monkeypatch.setitem(AGENTS, node, stub)
        monkeypatch.setitem(AGENTS, "qa_gate", StubAgent("QAGateAgent", {
            "gate_result": {"passed": True, "checks": [], "failed_gates": [], "gate_version": "1.0", "done": True},
            "gate_passed": True,
        }))
        monkeypatch.setitem(AGENTS, "lawyer_desk", StubAgent("LawyerDeskAgent", {
            "lawyer_result": {"awaiting_review": True, "done": True},
        }))

        result = _invoke(graph, {"case_id": "case_h", "trace_id": "trc_h", "client_input": {"description": "x"},
                                 "agents_done": [], "redteam_rounds": 0})
        # 在律师终审处暂停（interrupt）
        assert "__interrupt__" in result or (result.get("lawyer_result") or {}).get("awaiting_review")

    def test_resume_after_approval_delivers(self, graph, monkeypatch, db):
        stubs = happy_stubs()
        for node, stub in stubs.items():
            monkeypatch.setitem(AGENTS, node, stub)
        monkeypatch.setitem(AGENTS, "qa_gate", StubAgent("QAGateAgent", {
            "gate_result": {"passed": True, "checks": [], "failed_gates": [], "gate_version": "1.0", "done": True},
            "gate_passed": True,
        }))
        # 律师节点：有决定时返回 approved（由 resume 值驱动，这里直接用桩模拟审批后状态）
        monkeypatch.setitem(AGENTS, "lawyer_desk", StubAgent("LawyerDeskAgent", {
            "lawyer_result": {"awaiting_review": False, "action": "approved", "reviewer_id": "usr_l",
                              "comments": "同意", "done": True},
        }))
        monkeypatch.setitem(AGENTS, "delivery", StubAgent("DeliveryAgent", {
            "delivery_result": {"delivery_id": "dlv_x", "items": [], "done": True},
        }))
        monkeypatch.setitem(AGENTS, "case_ops", StubAgent("CaseOpsAgent", {
            "caseops_result": {"case_status": "delivered", "todos": [], "done": True},
        }))
        monkeypatch.setitem(AGENTS, "finance", StubAgent("FinanceAgent", {
            "finance_result": {"bill_amount": 50.0, "done": True},
        }))
        monkeypatch.setitem(AGENTS, "learning", StubAgent("LearningAgent", {
            "learning_result": {"stored": False, "reason": "stub", "done": True},
        }))

        result = _invoke(graph, {"case_id": "case_r", "trace_id": "trc_r", "client_input": {"description": "x"},
                                 "agents_done": [], "redteam_rounds": 0}, thread_id="t-resume")
        assert (result.get("delivery_result") or {}).get("delivery_id") == "dlv_x"
        assert result["caseops_result"]["case_status"] == "delivered"
        # 完整 16 Agent 链路标记（除 human_degrade 外全部节点）
        assert "DeliveryAgent" in result["agents_done"]
        assert "FinanceAgent" in result["agents_done"]
        assert "LearningAgent" in result["agents_done"]


class TestDegradePaths:
    def test_conflict_hit_degrades(self, graph, monkeypatch, db):
        stubs = happy_stubs()
        stubs["conflict"] = StubAgent("ConflictAgent", {
            "conflict_result": {"conflict_hit": True,
                                "conflicts": [{"type": "opposing_is_client", "detail": "x"}], "done": True},
        })
        for node, stub in stubs.items():
            monkeypatch.setitem(AGENTS, node, stub)
        monkeypatch.setitem(AGENTS, "case_ops", StubAgent("CaseOpsAgent", {
            "caseops_result": {"case_status": "blocked", "todos": [], "done": True},
        }))

        result = _invoke(graph, {"case_id": "case_c", "trace_id": "trc_c", "client_input": {},
                                 "agents_done": [], "redteam_rounds": 0}, thread_id="t-conflict")
        assert result["degraded_to_human"] is True
        assert result["caseops_result"]["case_status"] == "blocked"
        assert "FactAgent" not in result["agents_done"]  # 利冲阻断，不进入自动化

    def test_agent_failure_degrades(self, graph, monkeypatch, db):
        stubs = happy_stubs()
        stubs["fact"] = StubAgent("FactAgent", {"done": True}, fail=True)
        for node, stub in stubs.items():
            monkeypatch.setitem(AGENTS, node, stub)
        monkeypatch.setitem(AGENTS, "case_ops", StubAgent("CaseOpsAgent", {
            "caseops_result": {"case_status": "blocked", "todos": [], "done": True},
        }))

        result = _invoke(graph, {"case_id": "case_f", "trace_id": "trc_f", "client_input": {},
                                 "agents_done": [], "redteam_rounds": 0}, thread_id="t-fail")
        assert result["degraded_to_human"] is True
        assert "FactAgent" not in result["agents_done"]
        assert any("fact" in e for e in result.get("errors", []))

    def test_qa_fail_two_rounds_then_degrade(self, graph, monkeypatch, db):
        stubs = happy_stubs()
        for node, stub in stubs.items():
            monkeypatch.setitem(AGENTS, node, stub)
        monkeypatch.setitem(AGENTS, "qa_gate", StubAgent("QAGateAgent", {
            "gate_result": {"passed": False, "checks": [], "failed_gates": ["G1"], "done": True},
            "gate_passed": False,
        }))

        class CountingRedteam(StubAgent):
            def input_keys(self):
                return ["case_id", "redteam_rounds"]

            def run(self, state, ctx):
                rounds = (state.get("redteam_rounds") or 0) + 1
                return {
                    "current_agent": self.name,
                    "agents_done": [*state.get("agents_done", []), self.name],
                    "redteam_result": {"attacks": [], "round": rounds, "done": True},
                    "redteam_rounds": rounds,
                }

        monkeypatch.setitem(AGENTS, "redteam", CountingRedteam("RedTeamAgent", {}))
        monkeypatch.setitem(AGENTS, "case_ops", StubAgent("CaseOpsAgent", {
            "caseops_result": {"case_status": "blocked", "todos": [], "done": True},
        }))

        result = _invoke(graph, {"case_id": "case_q", "trace_id": "trc_q", "client_input": {},
                                 "agents_done": [], "redteam_rounds": 0}, thread_id="t-qa")
        assert result["degraded_to_human"] is True
        assert result["redteam_rounds"] == 2  # 恰好两轮对抗后降级
        assert (result.get("delivery_result") or {}) == {}

    def test_force_manual_skips_automation(self, graph, monkeypatch, db):
        stubs = happy_stubs()
        stubs["triage"] = StubAgent("TriageAgent", {
            "triage_result": {"category": "刑事", "risk_level": "high", "force_manual": True,
                              "force_manual_hits": ["刑事"], "auto_capable": False, "done": True},
            "force_manual": True,
        })
        for node, stub in stubs.items():
            monkeypatch.setitem(AGENTS, node, stub)
        monkeypatch.setitem(AGENTS, "lawyer_desk", StubAgent("LawyerDeskAgent", {
            "lawyer_result": {"awaiting_review": True, "done": True},
        }))

        result = _invoke(graph, {"case_id": "case_m", "trace_id": "trc_m", "client_input": {},
                                 "agents_done": [], "redteam_rounds": 0}, thread_id="t-manual")
        assert result.get("force_manual") is True
        # 强制人工：跳过全部自动化 Agent，直接律师终审
        assert "FactAgent" not in result["agents_done"]
        assert "DraftAgent" not in result["agents_done"]
        assert "QAGateAgent" not in result["agents_done"]


class TestWorkerAwaitingSummary:
    """回归：LangGraph interrupt 挂起时 lawyer_result 未写入 state，Celery 终态与待审通知必须仍能识别"""

    def test_real_graph_interrupt_detected(self, graph, monkeypatch, db):
        from worker.tasks import _awaiting_lawyer, _summarize

        for node, stub in happy_stubs().items():
            monkeypatch.setitem(AGENTS, node, stub)
        monkeypatch.setitem(
            AGENTS,
            "qa_gate",
            StubAgent(
                "QAGateAgent",
                {
                    "gate_result": {"passed": True, "checks": [], "failed_gates": [], "done": True},
                    "gate_passed": True,
                },
            ),
        )
        monkeypatch.setitem(
            AGENTS,
            "lawyer_desk",
            StubAgent(
                "LawyerDeskAgent",
                {
                    "lawyer_result": {"awaiting_review": True, "done": True},
                },
            ),
        )
        result = _invoke(
            graph,
            {
                "case_id": "case_int_sum",
                "trace_id": "trc_int_sum",
                "client_input": {},
                "agents_done": [],
                "redteam_rounds": 0,
            },
            thread_id="t-int-summary",
        )
        assert "__interrupt__" in result
        assert not (result.get("lawyer_result") or {}).get("awaiting_review")
        assert _awaiting_lawyer(result) is True
        assert _summarize(result) == "awaiting_lawyer_review"

    def test_interrupt_payload_and_terminal_precedence(self):
        from worker.tasks import _awaiting_lawyer, _summarize

        assert _awaiting_lawyer({"lawyer_result": {"awaiting_review": True}}) is True
        other_intr = [{"value": {"type": "other_review"}}]
        assert _awaiting_lawyer({"__interrupt__": other_intr}) is False
        assert _summarize({"__interrupt__": other_intr}) == "in_progress"
        assert (
            _summarize({"degraded_to_human": True, "__interrupt__": [{"value": {"type": "lawyer_review"}}]})
            == "degraded_to_human"
        )
        assert _summarize({"delivery_result": {"delivery_id": "d1"}}) == "delivered"

    def test_pending_review_notification_emitted(self, monkeypatch):
        from langgraph.types import Interrupt

        import backend.app.notify.service as notify_mod
        from worker.tasks import _emit_pipeline_notifications, _summarize

        sent: list[dict] = []
        monkeypatch.setattr(
            notify_mod, "notify_case_event", lambda case_id, **kw: sent.append({"case_id": case_id, **kw})
        )
        res = {"__interrupt__": [Interrupt(value={"type": "lawyer_review", "case_id": "case_notify", "package": {}})]}
        _emit_pipeline_notifications("case_notify", _summarize(res), res, "trc_notify")
        assert len(sent) == 1
        assert sent[0]["type"] == "pending_review"
        assert sent[0]["dedup_key"] == "pending_review:case_notify:trc_notify"
