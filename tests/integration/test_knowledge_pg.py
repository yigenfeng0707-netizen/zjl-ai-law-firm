"""阶段二集成测试（真实 PG16+pgvector / Redis）

- 知识库种子入库（幂等）
- pgvector 向量检索 + 失效法条硬过滤（铁律②）
- 法条引用核验（铁律②③）
- LangGraph Postgres checkpoint：律师终审 interrupt 跨实例恢复（服务重启不丢任务）
"""

from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.integration

_integration_ok = pytest.mark.skipif(
    not os.getenv("DATABASE_URL", "").startswith("postgresql")
    or os.getenv("RUN_INTEGRATION", "0") != "1",
    reason="集成测试需要 RUN_INTEGRATION=1 且 DATABASE_URL 为 PostgreSQL",
)


@_integration_ok
class TestKnowledgePG:
    def test_seed_idempotent(self, db):
        from backend.app.knowledge.seed import seed_knowledge

        first = seed_knowledge(db)
        second = seed_knowledge(db)
        assert second["laws"] == 0  # 幂等：二次全跳过（首次可能已种子）
        assert second["ontology"] == 0
        assert second["precedents"] == 0
        assert second["templates"] == 0
        assert second["risk_rules"] == 0

    def test_rag_search_excludes_repealed(self, db):
        from backend.app.knowledge.rag import KnowledgeRAG
        from backend.app.knowledge.seed import seed_knowledge

        seed_knowledge(db)
        rag = KnowledgeRAG(db)
        hits = rag.search("当事人可以解除合同 情形", source_types=["law"], top_k=10)
        assert hits, "检索应命中"
        assert all(h.validity == "effective" for h in hits), "失效法条必须被检索层过滤（铁律②）"

    def test_citation_verification_blocks_repealed(self, db):
        from backend.app.knowledge.law_library import LawLibrary
        from backend.app.knowledge.seed import seed_knowledge

        seed_knowledge(db)
        lib = LawLibrary(db)
        checks, violations = lib.verify_text_citations(
            "依据《中华人民共和国民法典》第五百七十七条；另依《中华人民共和国合同法》第一百零七条"
        )
        assert len(checks) == 2
        assert not violations[0].ok or violations[0].law_name != "中华人民共和国民法典"
        assert any(v.law_name == "中华人民共和国合同法" for v in violations)

    def test_ontology_mapping_no_ai_definition(self, db):
        from backend.app.knowledge.ontology import OntologyLibrary
        from backend.app.knowledge.seed import seed_knowledge

        seed_knowledge(db)
        lib = OntologyLibrary(db)
        mapped, unmapped = lib.map_terms(["原告", "违约金", "完全编造的术语"])
        assert mapped.get("原告") == "ONT_PARTY"
        assert mapped.get("违约金") == "ONT_LIQUIDATED_DAMAGES"
        assert unmapped == ["完全编造的术语"]  # 未映射必须显式暴露，禁止 AI 自定义


@_integration_ok
class TestCheckpointPG:
    def test_interrupt_persists_across_instances(self, db, monkeypatch):
        """律师终审 interrupt：新图实例（模拟服务重启）从 PG checkpoint 恢复并完成交付"""
        from langgraph.types import Command

        from backend.app.agents import AGENTS
        from tests.unit.test_production_graph import DISCLAIMER_TEXT, StubAgent, happy_stubs
        from orchestrator.graph import build_production_graph, get_checkpointer

        for node, stub in happy_stubs().items():
            monkeypatch.setitem(AGENTS, node, stub)
        monkeypatch.setitem(AGENTS, "qa_gate", StubAgent("QAGateAgent", {
            "gate_result": {"passed": True, "checks": [], "failed_gates": [], "done": True},
            "gate_passed": True,
        }))
        monkeypatch.setitem(AGENTS, "delivery", StubAgent("DeliveryAgent", {
            "delivery_result": {"delivery_id": "dlv_pg", "items": [], "done": True},
        }))
        monkeypatch.setitem(AGENTS, "case_ops", StubAgent("CaseOpsAgent", {
            "caseops_result": {"case_status": "delivered", "todos": [], "done": True},
        }))
        monkeypatch.setitem(AGENTS, "finance", StubAgent("FinanceAgent", {
            "finance_result": {"bill_amount": 1.0, "done": True},
        }))
        monkeypatch.setitem(AGENTS, "learning", StubAgent("LearningAgent", {
            "learning_result": {"stored": False, "done": True},
        }))

        cp = get_checkpointer()
        cp.setup()
        thread_id = "case-pg-interrupt-test"

        # 实例 1：跑到律师终审 interrupt
        g1 = build_production_graph(checkpointer=cp)
        state = {"case_id": thread_id, "trace_id": "trc_pg", "client_input": {"description": "x"},
                 "agents_done": [], "redteam_rounds": 0}
        g1.invoke(state, config={"configurable": {"thread_id": thread_id}})

        # 律师审批数据注入（模拟 API 写入）
        g1.update_state(
            {"configurable": {"thread_id": thread_id}},
            {"lawyer_result": {"awaiting_review": False, "action": "approved",
                               "reviewer_id": "usr_l", "comments": "同意"}},
        )

        # 实例 2（模拟服务重启）：从 checkpoint 恢复并完成交付
        g2 = build_production_graph(checkpointer=cp)
        result = g2.invoke(Command(resume={"action": "approved", "reviewer_id": "usr_l"}),
                           config={"configurable": {"thread_id": thread_id}})
        assert (result.get("delivery_result") or {}).get("delivery_id") == "dlv_pg"
        assert result["caseops_result"]["case_status"] == "delivered"
