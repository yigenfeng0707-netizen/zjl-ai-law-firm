"""
集成测试（需 docker 基础设施：PG16+pgvector / Redis）

运行：pytest tests/integration -m integration
要求 DATABASE_URL 指向真实 PostgreSQL，且已执行 alembic upgrade head。
"""

import os

import pytest

pytestmark = pytest.mark.integration

pg_url = os.getenv("DATABASE_URL", "")
_integration_ok = pg_url.startswith("postgresql") and os.getenv("RUN_INTEGRATION", "0") == "1"

pytestmark_integrated = pytest.mark.skipif(
    not _integration_ok, reason="集成测试需要 RUN_INTEGRATION=1 且 DATABASE_URL 为 PostgreSQL"
)


@pytestmark_integrated
class TestPostgresInfrastructure:
    def test_pgvector_extension(self, db):
        from sqlalchemy import text

        row = db.execute(text("SELECT extname FROM pg_extension WHERE extname='vector'")).first()
        assert row is not None, "pgvector 扩展未启用"

    def test_audit_insert_only_trigger(self, db):
        """SPEC 1.4.2：审计日志 UPDATE/DELETE 必须被数据库拒绝

        用 write_audit 造合法记录（假哈希会永久污染只追加链，且无法删除），
        再验证数据库触发器拒绝 UPDATE/DELETE。
        """
        from sqlalchemy import text

        from backend.app.audit.service import write_audit

        write_audit(db, action="TEST_IMMUTABLE", actor_id="usr_t")
        db.commit()
        with pytest.raises(Exception):
            db.execute(text("UPDATE audit_logs SET detail='hack' WHERE action='TEST_IMMUTABLE'"))
            db.commit()
        db.rollback()  # PG 事务失败后必须回滚才能继续
        with pytest.raises(Exception):
            db.execute(text("DELETE FROM audit_logs WHERE action='TEST_IMMUTABLE'"))
            db.commit()
        db.rollback()

    def test_hash_chain_pg(self, db):
        from backend.app.audit.service import verify_chain, write_audit

        write_audit(db, action="INTEGRATION_TEST", actor_id="usr_i")
        db.commit()
        ok, _, _ = verify_chain(db)
        assert ok

    def test_hash_chain_pg_concurrent_append_no_fork(self, db):
        """并发多会话写审计时哈希链不分叉、verify_chain 全链通过"""
        from concurrent.futures import ThreadPoolExecutor

        from sqlalchemy.orm import sessionmaker

        from backend.app.audit.service import verify_chain, write_audit

        bind = db.get_bind()
        S = sessionmaker(bind=bind, autoflush=False, expire_on_commit=False)

        def worker(n: int) -> None:
            s = S()
            try:
                for j in range(4):
                    write_audit(s, action=f"CONCURRENT_CHAIN_{n}_{j}", actor_id=f"usr_chain_{n}")
                    s.commit()
            finally:
                s.close()

        with ThreadPoolExecutor(max_workers=8) as ex:
            list(ex.map(worker, range(8)))
        db.rollback()
        ok, count, broken = verify_chain(db)
        assert ok is True, f"链分叉或哈希不匹配：broken={broken[:10]}"
        assert count > 32


@pytestmark_integrated
class TestRedisInfra:
    def test_redis_ping(self):
        from backend.app.security.redis_client import _create_client

        client = _create_client()
        assert client.ping()
