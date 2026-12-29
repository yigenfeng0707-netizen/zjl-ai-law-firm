"""R4 生产升级预检/验收、流式与增量审计验链、K8s 清单静态校验单元测试"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest
import yaml
from sqlalchemy import text

from backend.app.audit.service import verify_chain, write_audit

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import preflight_prod_upgrade as pf  # noqa: E402
import validate_k8s_manifests as kv  # noqa: E402
import verify_prod_r4 as vp  # noqa: E402


def _set_alembic_version(db, version: str) -> None:
    bind = db.get_bind()
    ddl = (
        "CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) PRIMARY KEY)"
        if bind.dialect.name != "postgresql"
        else "SELECT 1"
    )
    db.execute(text(ddl))
    db.execute(text("DELETE FROM alembic_version"))
    db.execute(text("INSERT INTO alembic_version (version_num) VALUES (:v)"), {"v": version})
    db.commit()


@pytest.mark.unit
class TestVerifyChainStreaming:
    def test_batch_pagination_matches_full_and_detects_tamper(self, db):
        for i in range(7):
            write_audit(db, action=f"STREAM_CASE_{i}", actor_id=f"usr_{i % 3}")
        db.commit()

        ok_full, cnt_full, br_full = verify_chain(db)
        ok_b2, cnt_b2, br_b2 = verify_chain(db, batch_size=2)
        assert (ok_full, cnt_full, br_full) == (ok_b2, cnt_b2, br_b2) == (True, 7, [])

        # limit 保持原语义（最多校验前 N 行）
        ok_l, cnt_l, _ = verify_chain(db, limit=3, batch_size=2)
        assert ok_l is True and cnt_l == 3

        # 篡改第 3 行后小分页也能准确定位断点 ID
        from backend.app.models import AuditLog

        rows = db.query(AuditLog).order_by(AuditLog.id.asc()).all()
        rows[2].detail = '{"tampered": true}'
        db.commit()
        ok2, _, broken2 = verify_chain(db, batch_size=2)
        assert ok2 is False and rows[2].id in broken2

    def test_after_id_incremental_anchored_check(self, db):
        for i in range(5):
            write_audit(db, action=f"ANCHOR_CASE_{i}", actor_id=f"usr_{i}")
        db.commit()

        from backend.app.models import AuditLog

        rows = db.query(AuditLog).order_by(AuditLog.id.asc()).all()
        # 在第 2 行（rows[1]）制造历史断点；其后行的 prev_hash 仍指向 rows[1].record_hash 故后段链本身是衔接的
        rows[1].detail = '{"legacy_fork_note": "pre-existing"}'
        db.commit()

        ok_all, _, broken_all = verify_chain(db)
        assert ok_all is False and rows[1].id in broken_all

        # after_id 从 rows[1] 之后校验新增段（rows[2..4] 共 3 行）
        ok_inc, cnt_inc, broken_inc = verify_chain(db, after_id=rows[1].id, batch_size=1)
        assert ok_inc is True and cnt_inc == 3 and broken_inc == []

        # 再篡改新增段最后一行后增量校验必须发现
        rows[4].detail = '{"post_anchor_tamper": true}'
        db.commit()
        ok_inc2, cnt_inc2, broken_inc2 = verify_chain(db, after_id=rows[1].id, batch_size=2)
        assert ok_inc2 is False and cnt_inc2 == 3 and rows[4].id in broken_inc2


@pytest.mark.unit
class TestPreflightChecks:
    def test_pg_pool_budget_formula(self):
        assert pf.evaluate_pg_pool_budget(100, 4, 20, 10)["status"] == "BLOCK"
        assert pf.evaluate_pg_pool_budget(300, 4, 20, 10)["status"] == "PASS"
        # 默认 2 worker、池 12+8、预留 30 -> 70 <= 100
        ok = pf.evaluate_pg_pool_budget(100, 2, 12, 8)
        assert ok["status"] == "PASS" and ok["projected_total"] == 70

    def test_fake_redis_flag_evaluation(self):
        assert pf.evaluate_fake_redis_flag({"TEST_USE_FAKE_REDIS": "1"})["status"] == "BLOCK"
        assert pf.evaluate_fake_redis_flag({})["status"] == "PASS"
        assert pf.evaluate_fake_redis_flag({"TEST_USE_FAKE_REDIS": "1", "REDIS_HOST_REAL": "1"})["status"] == "PASS"

    def test_case_no_conflict_grouping_with_and_without_tenant_col(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session

        # 模拟 0012 迁移前（无 tenant_id、无唯一约束）与幂等重跑（已有 tenant_id、允许跨租户同号）两种真实 schema
        eng = create_engine("sqlite:///:memory:")
        try:
            with Session(eng) as s:
                s.execute(text("CREATE TABLE cases (id TEXT PRIMARY KEY, case_no VARCHAR(64))"))
                s.execute(
                    text("INSERT INTO cases (id, case_no) VALUES ('c1', 'ZJL-OLD-1'), ('c2', 'ZJL-OLD-1'), ('c3', 'ZJL-OK')")
                )
                s.commit()
                conflicts_pre = pf.find_case_no_conflicts(s, False)
                assert conflicts_pre == [{"tenant_id": "default(升级回填)", "case_no": "ZJL-OLD-1", "count": 2}]
                assert pf.evaluate_case_no_conflicts(conflicts_pre)["status"] == "BLOCK"
                # 清理重号后放行
                s.execute(text("DELETE FROM cases WHERE id = 'c2'"))
                s.commit()
                assert pf.evaluate_case_no_conflicts(pf.find_case_no_conflicts(s, False))["status"] == "PASS"

                # 幂等重跑场景：不同租户允许同 case_no，同租户重号才拦截
                s.execute(text("DROP TABLE cases"))
                s.execute(text("CREATE TABLE cases (id TEXT PRIMARY KEY, case_no VARCHAR(64), tenant_id VARCHAR(64))"))
                s.execute(
                    text(
                        "INSERT INTO cases (id, case_no, tenant_id) VALUES "
                        "('a1', 'ZJL-2026-1', 't1'), ('a2', 'ZJL-2026-1', 't2'), ('a3', 'ZJL-2026-1', 't1')"
                    )
                )
                s.commit()
                conflicts_post = pf.find_case_no_conflicts(s, True)
                assert conflicts_post == [{"tenant_id": "t1", "case_no": "ZJL-2026-1", "count": 2}]
        finally:
            eng.dispose()

    def test_run_preflight_on_sqlite(self, db):
        _set_alembic_version(db, pf.EXPECTED_PRE_REVISION)
        rep = pf.run_preflight(
            db, api_workers=2, env={"TEST_USE_FAKE_REDIS": "0", "DB_POOL_SIZE": "12", "DB_MAX_OVERFLOW": "8"}
        )
        assert rep["overall"] == "PASS"
        assert rep["tenant_tables_count"] == 29
        by_name = {c["name"]: c for c in rep["checks"]}
        assert by_name["alembic_version"]["status"] == "PASS"
        assert by_name["case_no_unique_precheck"]["status"] == "PASS"
        assert by_name["real_redis_backend"]["status"] == "PASS"

        bad = pf.run_preflight(db, api_workers=2, env={"TEST_USE_FAKE_REDIS": "1"})
        assert bad["overall"] == "BLOCK"


@pytest.mark.unit
class TestVerifyProdR4:
    def test_evaluate_schema_columns_pure(self):
        tables = ("t1", "t2", "t3")
        ok = vp.evaluate_schema_columns([("t1", "NO"), ("t2", "NO"), ("t3", "NO")], tables)
        assert ok["status"] == "PASS"
        bad_missing = vp.evaluate_schema_columns([("t1", "NO")], tables)
        assert bad_missing["status"] == "FAIL" and bad_missing["missing_tables"] == ["t2", "t3"]
        bad_null = vp.evaluate_schema_columns([("t1", "NO"), ("t2", "YES"), ("t3", "NO")], tables)
        assert bad_null["status"] == "FAIL" and bad_null["nullable_tables"] == ["t2"]

    def test_orm_coverage_and_runtime_filter(self, db):
        assert vp.check_orm_tenant_model_coverage()["status"] == "PASS"
        assert vp.check_orm_runtime_filter(db)["status"] == "PASS"

    def test_run_verification_full_sqlite(self, db):
        _set_alembic_version(db, vp.expected_alembic_head())
        rep = vp.run_verification(db, env={"TEST_USE_FAKE_REDIS": "0"})
        assert rep["overall"] == "PASS", [c for c in rep["checks"] if c["status"] != "PASS"]


@pytest.mark.unit
class TestK8sStaticManifest:
    def test_current_manifest_static_rules_pass(self):
        docs = list(yaml.safe_load_all((ROOT / "k8s" / "platform.yaml").read_text(encoding="utf-8")))
        rep = kv.validate_documents(docs)
        assert rep["static_rules_passed"] is True, rep["errors"]
        assert rep["errors"] == []
        # Secret 占位如实保留 => 未注入真实密钥前不可直接判为生产可 apply
        assert rep["ready_for_production_apply"] is False

    def test_detects_missing_pdb_probe_and_fake_redis(self):
        raw = (ROOT / "k8s" / "platform.yaml").read_text(encoding="utf-8")
        docs = list(yaml.safe_load_all(raw))
        mutated = copy.deepcopy(docs)
        # 移除 PDB、去掉 redis 探针、把 TEST_USE_FAKE_REDIS 改回 1
        mutated = [d for d in mutated if not (isinstance(d, dict) and d.get("kind") == "PodDisruptionBudget")]
        for d in mutated:
            if d and d.get("kind") == "ConfigMap":
                d["data"]["TEST_USE_FAKE_REDIS"] = "1"
            if d and d.get("kind") == "Deployment" and d["metadata"]["name"] == "zjl-redis":
                d["spec"]["template"]["spec"]["containers"][0].pop("livenessProbe", None)
        rep = kv.validate_documents(mutated)
        assert rep["static_rules_passed"] is False and rep["overall"] == "FAIL"
        assert any("PodDisruptionBudget" in e for e in rep["errors"])
        assert any("livenessProbe" in e for e in rep["errors"])
        assert any("TEST_USE_FAKE_REDIS" in e for e in rep["errors"])
