"""草稿/待复核/已下线知识不得参与检索、引用核验、风险规则与模板生成（SPEC KB-02/铁律②）"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit

from backend.app.agents.draft import DraftAgent  # noqa: E402
from backend.app.agents.risk import RiskAgent  # noqa: E402
from backend.app.knowledge.law_library import LawLibrary  # noqa: E402
from backend.app.knowledge.rag import KnowledgeRAG  # noqa: E402
from backend.app.models import DocTemplate, LawArticle, RiskRule  # noqa: E402
from tests.unit.test_agent_logic import make_ctx  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_kb(db):
    for model in (LawArticle, RiskRule, DocTemplate):
        db.query(model).delete()
    db.commit()
    yield
    db.rollback()


class TestLawPublicationGuard:
    def test_draft_law_hidden_from_search_citation_and_rag(self, db):
        law = LawArticle(
            law_name="中华人民共和国测试法",
            law_code="TEST_PUB_GUARD",
            article_no="第一条",
            content="发布状态守卫专用条款文本。",
            validity="effective",
            status="draft",
        )
        db.add(law)
        db.commit()
        rag = KnowledgeRAG(db)
        rag.upsert_chunk(
            source_type="law",
            source_id=law.id,
            chunk_text=f"《{law.law_name}》{law.article_no}：{law.content}",
            validity="effective",
        )
        db.commit()

        lib = LawLibrary(db)
        assert lib.search("发布状态守卫") == []
        chk = lib.verify_citation("中华人民共和国测试法", "第一条")
        assert chk.ok is False and "未处于发布状态" in (chk.reason or "")
        assert all(h.source_id != law.id for h in rag.search("发布状态守卫专用条款文本", top_k=10))

        law.status = "published"
        db.commit()
        assert len(lib.search("发布状态守卫")) == 1
        assert lib.verify_citation("中华人民共和国测试法", "第一条").ok is True
        assert any(h.source_id == law.id for h in rag.search("发布状态守卫专用条款文本", top_k=10))

    def test_deprecated_status_blocks_even_if_validity_not_synced(self, db):
        law = LawArticle(
            law_name="中华人民共和国已下线测试法",
            article_no="第二条",
            content="已下线但误留 effective 的条文内容。",
            validity="effective",
            status="deprecated",
        )
        db.add(law)
        db.commit()
        assert LawLibrary(db).verify_citation(law.law_name, "第二条").ok is False
        assert LawLibrary(db).search("已下线但误留") == []


class TestRuleAndTemplateGuard:
    def test_draft_rule_not_matched_by_risk_agent(self, db, monkeypatch):
        draft_rule = RiskRule(
            code="RR_DRAFT_ONLY",
            name="草稿规则",
            rule_type="contract",
            pattern="包含「草稿专属关键词」",
            severity="critical",
            suggestion="草稿规则不应命中",
            enabled=True,
            status="draft",
        )
        pub_rule = RiskRule(
            code="RR_PUB_ONLY",
            name="发布规则",
            rule_type="contract",
            pattern="包含「草稿专属关键词」",
            severity="high",
            suggestion="发布规则命中",
            enabled=True,
            status="published",
        )
        db.add_all([draft_rule, pub_rule])
        db.commit()
        agent = RiskAgent()
        monkeypatch.setattr(agent, "llm_json_optional", lambda *a, **kw: {"risks": []})
        out = agent.run(
            {"case_id": "c1", "client_input": {"description": "材料包含草稿专属关键词"}},
            make_ctx(db),
        )["risk_result"]
        codes = {r["code"] for r in out["risks"]}
        assert codes == {"RR_PUB_ONLY"}

    def test_draft_template_rejected_by_draft_agent(self, db, monkeypatch):
        tpl = DocTemplate(
            code="TPL_INDICTMENT",
            name="测试起诉状",
            doc_type="indictment",
            body="正文 {{诉讼请求}}",
            version="1.0",
            status="draft",
        )
        db.add(tpl)
        db.commit()
        agent = DraftAgent()
        with pytest.raises(ValueError, match="未发布"):
            agent.run({"doc_type": "indictment"}, make_ctx(db))

        tpl.status = "published"
        db.commit()
        monkeypatch.setattr(agent, "llm_complete", lambda *a, **kw: {"content": "草稿正文", "meta": {}})
        out = agent.run({"doc_type": "indictment"}, make_ctx(db))
        assert out["draft_result"]["template_version"] == "1.0"
