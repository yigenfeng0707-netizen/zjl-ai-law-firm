"""知识库扩容与种子幂等单测（T-15 / SPEC KB-01）"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit

from backend.app.knowledge import seed, verify_rollout  # noqa: E402
from backend.app.knowledge.data.ontology_extra import ONTOLOGY_EXTRA, ONTOLOGY_RELATIONS_EXTRA  # noqa: E402
from backend.app.knowledge.data.risk_rules_extra import RISK_RULES_EXTRA  # noqa: E402
from backend.app.knowledge.data.templates_extra import DISCLAIMER, TEMPLATES_EXTRA  # noqa: E402
from backend.app.models import (  # noqa: E402
    DocTemplate,
    KbChunk,
    LawArticle,
    LawVersion,
    OntologyEntity,
    OntologyRelation,
    Precedent,
    RiskRule,
)
from scripts.harvest_pkulaw import parse_case_search  # noqa: E402

_KB_MODELS = (
    KbChunk,
    LawVersion,
    OntologyRelation,
    OntologyEntity,
    RiskRule,
    DocTemplate,
    Precedent,
    LawArticle,
)


@pytest.fixture(autouse=True)
def _fast_embed(monkeypatch, db):
    """单测不请求外部 embedding 端点，并隔离知识表避免跨用例污染"""
    from backend.app.knowledge import rag

    monkeypatch.setattr(rag, "embed", rag.mock_embed)
    if db.get_bind().dialect.name != "postgresql":
        for model in _KB_MODELS:
            db.query(model).delete()
        db.commit()
    yield
    if db.get_bind().dialect.name != "postgresql":
        db.rollback()
        for model in _KB_MODELS:
            db.query(model).delete()
        db.commit()


CASE_SEARCH_SAMPLE = """命中 551，本页 20 条，第 1 页。
next_cursor：abc123
- [（2025）京73民终1734号](https://www.pkulaw.com/pfnl/abc.html?way=mcp) 指导性案例282号：商标侵权案 — 北京知识产权法院，2026-08-13，指导性案例，侵害商标权纠纷
  gid：deadbeef
  文书类型：判决书；结果类型：全部改判
  裁判要点：被诉侵权人在相同或类似商品上使用包含权利商标要素的标识，不易导致混淆的，不构成商标侵权。
  裁判结果：库里没有裁判主文
- [指导性案例268号：严某聪案](https://www.pkulaw.com/pfnl/def.html?way=mcp) 指导性案例268号：严某聪案 — 最高人民法院，2025-01-20，指导性案例，以危险方法危害公共安全罪
  gid：cafebabe
  裁判要点：吸食毒品后驾车连续冲撞的，应认定具有危害公共安全故意。
  刑罚原文：判处死刑，剥夺政治权利终身。
"""


class TestExpansionData:
    def test_templates_scale_and_placeholders(self):
        assert len(seed.ALL_TEMPLATES) >= 30
        codes = [t["code"] for t in seed.ALL_TEMPLATES]
        assert len(codes) == len(set(codes))
        for t in TEMPLATES_EXTRA:
            assert DISCLAIMER in t["body"]
            for field in t["required_fields"]:
                assert "{{" + field + "}}" in t["body"]

    def test_risk_rules_scale_and_fields(self):
        assert len(seed.ALL_RISK_RULES) >= 50
        codes = [r["code"] for r in seed.ALL_RISK_RULES]
        assert len(codes) == len(set(codes))
        for r in RISK_RULES_EXTRA:
            assert r["severity"] in ("low", "medium", "high", "critical")
            assert r["pattern"] and r["suggestion"]

    def test_ontology_scale(self):
        assert len(ONTOLOGY_EXTRA) >= 20
        assert len(ONTOLOGY_RELATIONS_EXTRA) >= 10
        assert len(seed.ALL_ONTOLOGY) >= 40
        assert len({o[0] for o in seed.ALL_ONTOLOGY}) == len(seed.ALL_ONTOLOGY)

    def test_dry_run_reports_targets(self, capsys):
        assert seed.main(["--dry-run"]) == 0
        out = capsys.readouterr().out
        assert "templates" in out and "risk_rules" in out and "distinct_effective_laws" in out

    def test_law_scale_dedup_and_historical_versions(self):
        keys = [(i["law_name"], i["article_no"]) for i in seed.ALL_LAWS]
        assert len(keys) == len(set(keys))
        assert all(len(k[0]) <= 64 for k in keys)
        effective_names = {
            i["law_name"]
            for i in seed.ALL_LAWS
            if not i.get("repeal_date") and (i.get("validity") or "effective") == "effective"
        }
        assert len(effective_names) >= 100
        assert all(i["validity"] == "amended" for i in seed.ALL_LAWS if "（1982年）" in i["law_name"])
        assert len(seed.ALL_PRECEDENTS) >= 50


class TestCommercialSourceDraftPolicy:
    """V3.0 LAW-01：商业数据源采集条目默认只入草稿区，官方/人工基线直接发布。"""

    def test_source_classification(self):
        assert seed.is_commercial_source({"source": "北大法宝"}) is True
        assert seed.is_commercial_source({"source_url": "https://www.pkulaw.com/chl/x.html"}) is True
        assert (
            seed.is_commercial_source({"source": "国家法律法规数据库", "source_url": "https://flk.npc.gov.cn/x"})
            is False
        )
        assert seed.is_commercial_source({"source": "全国人民代表大会公报"}) is False

    def test_commercial_draft_flag_controls_new_row_status(self, db, monkeypatch):
        official = {
            "law_name": "中华人民共和国测试官方基线法",
            "article_no": "第一条",
            "content": "官方基线测试条文。",
            "source": "国家法律法规数据库",
            "source_url": "https://flk.npc.gov.cn/x",
        }
        commercial = {
            "law_name": "中华人民共和国测试商业采集法",
            "article_no": "第一条",
            "content": "商业采集测试条文。",
            "source": "北大法宝",
            "source_url": "https://www.pkulaw.com/chl/x.html",
        }
        precedent_official = {
            "case_no": "测试案例-人工基线",
            "title": "人工基线案例",
            "court": "最高人民法院",
            "summary": "人工基线摘要",
        }
        precedent_commercial = {
            "case_no": "测试案例-商业采集",
            "title": "商业采集案例",
            "court": "最高人民法院",
            "summary": "商业采集摘要",
            "source_url": "https://www.pkulaw.com/pfnl/x.html",
        }
        monkeypatch.setattr(seed, "ALL_LAWS", [official, commercial])
        monkeypatch.setattr(seed, "ALL_PRECEDENTS", [precedent_official, precedent_commercial])

        seed.seed_knowledge(db, only="laws,precedents", commercial_as_draft=True)
        assert db.query(LawArticle).filter_by(law_name=official["law_name"]).one().status == "published"
        assert db.query(LawArticle).filter_by(law_name=commercial["law_name"]).one().status == "draft"
        assert db.query(Precedent).filter_by(case_no=precedent_official["case_no"]).one().status == "published"
        assert db.query(Precedent).filter_by(case_no=precedent_commercial["case_no"]).one().status == "draft"

        # 关闭开关时（默认兼容旧行为）新条目按 published 写入
        db.query(LawArticle).delete()
        db.query(Precedent).delete()
        db.query(KbChunk).delete()
        db.commit()
        seed.seed_knowledge(db, only="laws,precedents", commercial_as_draft=False)
        assert db.query(LawArticle).filter_by(law_name=commercial["law_name"]).one().status == "published"
        assert db.query(Precedent).filter_by(case_no=precedent_commercial["case_no"]).one().status == "published"


class TestTemporalComparison:
    """PG 的 TIMESTAMPTZ 读回为 aware datetime，种子幂等比较必须不受 naive/aware 影响。"""

    def test_apply_changes_ignores_naive_aware_equivalence(self):
        from datetime import UTC, datetime

        class Obj:
            effective_date = datetime(2021, 1, 1, tzinfo=UTC)
            note = "same"

        obj = Obj()
        assert seed._apply_changes(obj, {"effective_date": datetime(2021, 1, 1), "note": "same"}) is False
        assert seed._apply_changes(obj, {"effective_date": datetime(2021, 1, 2), "note": "same"}) is True


class TestVerifyRollout:
    def test_report_counts_and_citation_sample(self, db, monkeypatch):
        official = {
            "law_name": "中华人民共和国测试官方基线法",
            "article_no": "第一条",
            "content": "官方基线测试条文。",
            "validity": "effective",
            "source": "国家法律法规数据库",
            "source_url": "https://flk.npc.gov.cn/x",
        }
        draft_law = {
            "law_name": "中华人民共和国测试商业采集法",
            "article_no": "第一条",
            "content": "商业采集测试条文。",
            "validity": "effective",
            "source": "北大法宝",
            "source_url": "https://www.pkulaw.com/chl/x.html",
        }
        monkeypatch.setattr(seed, "ALL_LAWS", [official, draft_law])
        seed.seed_knowledge(db, only="laws", commercial_as_draft=True)
        monkeypatch.setattr(verify_rollout, "get_session_sync", lambda: db)
        monkeypatch.setattr(db, "close", lambda: None)

        report = verify_rollout.collect_report(sample_size=1)
        assert report["counts"]["effective_laws"] == 1
        assert report["counts"]["draft_or_unpublished_laws"] == 1
        assert report["counts"]["distinct_effective_laws"] == 1
        assert report["citation_sample_size"] == 1
        assert report["citation_all_ok"] is True
        # 小样本未达规模阈值，必须显式失败而不是假通过
        assert report["passed"] is False
        assert any("distinct_effective_laws" in f for f in report["failures"])


class TestCaseSearchParser:
    def test_parse_case_search(self):
        res = parse_case_search(CASE_SEARCH_SAMPLE)
        assert res["next_cursor"] == "abc123"
        assert len(res["items"]) == 2
        first, second = res["items"]
        assert first["case_no"] == "（2025）京73民终1734号"
        assert first["court"] == "北京知识产权法院"
        assert first["gid"] == "deadbeef"
        assert "不构成商标侵权" in first["summary"]
        assert second["case_no"].startswith("指导性案例268号")
        assert "判处死刑" in second["holding"]


class TestSeedIdempotency:
    def test_seed_twice_inserts_zero_on_second_run(self, db):
        first = seed.seed_knowledge(db, only="templates,risk_rules,ontology")
        second = seed.seed_knowledge(db, only="templates,risk_rules,ontology")
        assert first["templates"] >= 30
        assert first["risk_rules"] >= 50
        assert first["ontology"] >= 40
        assert second["templates"] == 0 and second["risk_rules"] == 0 and second["ontology"] == 0
        assert db.query(DocTemplate).count() >= 30
        assert db.query(RiskRule).count() >= 50
        assert db.query(OntologyEntity).count() >= 40

    def test_law_seed_sets_published_and_hash(self, db):
        first = seed.seed_knowledge(db, only="laws")
        second = seed.seed_knowledge(db, only="laws", rebuild_embeddings=False)
        assert first["laws"] == len(seed.ALL_LAWS)
        assert second["laws"] == 0 and second["skipped"] == len(seed.ALL_LAWS)
        assert second["updated"] == 0 and second["chunks_rebuilt"] == 0
        row = db.query(LawArticle).first()
        assert row.status == "published" and len(row.raw_sha256) == 64 and row.law_code == row.law_name
        assert db.query(KbChunk).filter(KbChunk.source_type == "law").count() >= len(seed.ALL_LAWS)

    def test_full_seed_idempotent_no_vector_rebuild(self, db):
        first = seed.seed_knowledge(db)
        second = seed.seed_knowledge(db)
        assert first["law_versions"] > 0 and first["precedents"] >= 50
        for key in ("laws", "law_versions", "precedents", "templates", "risk_rules", "ontology", "updated"):
            assert second[key] == 0, key
        assert second["chunks_rebuilt"] == 0
