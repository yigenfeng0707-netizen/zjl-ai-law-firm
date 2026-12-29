#!/usr/bin/env python3
"""生产升级到 R4（0012_r4_multi_tenant）前的只读预检（不写库、不迁移）。

检查项：
1. Alembic 当前版本可读，确认前置版本（0011_r3_evidence_portal 或已升级状态）；
2. PG 连接池预算：API_WORKERS * (DB_POOL_SIZE + DB_MAX_OVERFLOW) + 预留余量 <= max_connections；
3. 限流/防重放后端：TEST_USE_FAKE_REDIS 生效值必须为 "0"（真实 Redis）；
4. cases.case_no 重号冲突预检（0012 建 (tenant_id, case_no) 唯一约束的前置条件，未加列前按全部回填 default 口径）；
5. 审计哈希链现状：流式全链校验并给出链尾基线锚点（若存在历史分叉如实 WARN，给出 after_id 增量验收锚点，不改历史审计行）；
6. 关键表规模统计（辅助评估停机窗口与迁移耗时）。

用法：
    python scripts/preflight_prod_upgrade.py --api-workers 2 --out quality/reports/preflight_prod.json
退出码：BLOCK=2；WARN 默认 0（--strict-warn 时 1）；全部 PASS 为 0。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from backend.app.audit.service import verify_chain  # noqa: E402

MIGRATION_FILE = ROOT / "alembic" / "versions" / "0012_r4_multi_tenant.py"
EXPECTED_PRE_REVISION = "0011_r3_evidence_portal"
R4_REVISION = "0012_r4_multi_tenant"


def load_tenant_tables() -> tuple[str, ...]:
    """从 0012 迁移文件加载 29 张租户业务表清单（避免与迁移口径漂移）"""
    spec = importlib.util.spec_from_file_location("r4_0012_migration_meta", MIGRATION_FILE)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载迁移文件：{MIGRATION_FILE}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    tables = tuple(mod.TENANT_TABLES)
    if len(tables) != 29:
        raise RuntimeError(f"租户业务表应为 29 张，实际 {len(tables)}")
    return tables


def evaluate_pg_pool_budget(
    max_connections: int,
    api_workers: int,
    pool_size: int,
    max_overflow: int,
    reserve: int = 30,
) -> dict:
    per_worker = pool_size + max_overflow
    api_total = api_workers * per_worker
    budget_total = api_total + reserve
    ok = budget_total <= max_connections
    return {
        "name": "pg_pool_budget",
        "status": "PASS" if ok else "BLOCK",
        "max_connections": max_connections,
        "api_workers": api_workers,
        "per_worker_pool": per_worker,
        "api_max_connections": api_total,
        "reserve_for_celery_and_ops": reserve,
        "projected_total": budget_total,
        "headroom": max_connections - budget_total,
        "message": (
            "连接池预算满足 max_connections 约束"
            if ok
            else f"连接池预算 {budget_total} 超出 PG max_connections={max_connections}；请提高 max_connections 或下调池参数/API_WORKERS"
        ),
    }


def evaluate_fake_redis_flag(env: Mapping[str, str]) -> dict:
    # 与 backend.app.security.redis_client 默认口径一致：未设置时默认 "0"
    effective = env.get("TEST_USE_FAKE_REDIS", "0").strip()
    host_real = env.get("REDIS_HOST_REAL", "").strip()
    use_real = effective != "1" or host_real != ""
    return {
        "name": "real_redis_backend",
        "status": "PASS" if use_real else "BLOCK",
        "TEST_USE_FAKE_REDIS": effective,
        "REDIS_HOST_REAL": host_real,
        "message": "限流/防重放使用真实 Redis"
        if use_real
        else "TEST_USE_FAKE_REDIS=1 会退回进程内 FakeRedis，多 worker 限流与防重放将失效",
    }


def evaluate_case_no_conflicts(conflicts: list[dict]) -> dict:
    return {
        "name": "case_no_unique_precheck",
        "status": "PASS" if not conflicts else "BLOCK",
        "conflict_count": len(conflicts),
        "sample_conflicts": conflicts[:20],
        "message": "无 case_no 重号冲突，可安全创建 (tenant_id, case_no) 复合唯一约束"
        if not conflicts
        else "存在 case_no 重号，必须先人工清理重号再执行 0012 迁移（否则唯一约束建表失败）",
    }


def find_case_no_conflicts(db: Session, has_tenant_column: bool) -> list[dict]:
    """查询 cases 表未来唯一约束下的重号分组；未加 tenant_id 列时按全部回填 default 口径"""
    if has_tenant_column:
        sql = (
            "SELECT tenant_id, case_no, COUNT(*) AS cnt FROM cases "
            "WHERE case_no IS NOT NULL GROUP BY tenant_id, case_no HAVING COUNT(*) > 1 LIMIT 50"
        )
        rows = db.execute(text(sql)).all()
        return [{"tenant_id": r[0], "case_no": r[1], "count": int(r[2])} for r in rows]
    sql = "SELECT case_no, COUNT(*) AS cnt FROM cases WHERE case_no IS NOT NULL GROUP BY case_no HAVING COUNT(*) > 1 LIMIT 50"
    rows = db.execute(text(sql)).all()
    return [{"tenant_id": "default(升级回填)", "case_no": r[0], "count": int(r[1])} for r in rows]


def _table_has_column(db: Session, table: str, column: str) -> bool:
    bind = db.get_bind()
    if bind.dialect.name == "postgresql":
        row = db.execute(
            text(
                "SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() "
                "AND table_name = :t AND column_name = :c"
            ),
            {"t": table, "c": column},
        ).first()
    else:
        # SQLite 兼容路径（用于本地测试与预检演练）
        rows = db.execute(text(f"PRAGMA table_info({table})")).all()  # noqa: S608 表名来自内部固定常量
        return any(r[1] == column for r in rows)
    return row is not None


def _scalar_or_none(db: Session, sql: str):
    try:
        return db.execute(text(sql)).scalar()
    except Exception:
        return None


def run_preflight(
    db: Session,
    *,
    api_workers: int = 2,
    env: Mapping[str, str] | None = None,
    reserve_connections: int = 30,
) -> dict:
    env = env if env is not None else os.environ
    bind = db.get_bind()
    dialect = bind.dialect.name if bind is not None else "unknown"
    checks: list[dict] = []

    # 1. Alembic 当前版本
    alembic_ver = _scalar_or_none(db, "SELECT version_num FROM alembic_version LIMIT 1")
    rev_status = "PASS" if alembic_ver in (EXPECTED_PRE_REVISION, R4_REVISION) else "WARN"
    if alembic_ver is None:
        rev_status = "BLOCK"
    checks.append(
        {
            "name": "alembic_version",
            "status": rev_status,
            "current": alembic_ver,
            "expected_pre": EXPECTED_PRE_REVISION,
            "target": R4_REVISION,
            "message": f"当前迁移版本 {alembic_ver}，预期待升级基线 {EXPECTED_PRE_REVISION} 或已升级 {R4_REVISION}",
        }
    )

    # 2. PG 连接池预算
    max_conn_raw = _scalar_or_none(db, "SHOW max_connections")
    max_conn = int(max_conn_raw) if max_conn_raw is not None else 100
    pool_chk = evaluate_pg_pool_budget(
        max_connections=max_conn,
        api_workers=api_workers,
        pool_size=int(env.get("DB_POOL_SIZE", "12")),
        max_overflow=int(env.get("DB_MAX_OVERFLOW", "8")),
        reserve=reserve_connections,
    )
    checks.append(pool_chk)

    # 3. 真实 Redis 配置
    checks.append(evaluate_fake_redis_flag(env))

    # 4. case_no 冲突预检（依赖 cases 表存在）
    has_cases = _table_exists(db, "cases")
    conflicts = find_case_no_conflicts(db, _table_has_column(db, "cases", "tenant_id")) if has_cases else []
    checks.append(evaluate_case_no_conflicts(conflicts))

    # 5. 审计链现状与基线锚点（只读）
    ok, verified, broken = verify_chain(db)
    tail = (
        db.execute(text("SELECT id, record_hash, created_at FROM audit_logs ORDER BY id DESC LIMIT 1")).first()
        if _table_exists(db, "audit_logs")
        else None
    )
    baseline_anchor = (
        {"last_record_id": int(tail[0]), "last_record_hash": tail[1], "last_record_at": str(tail[2])} if tail else None
    )
    checks.append(
        {
            "name": "audit_chain_baseline",
            "status": "PASS" if ok else "WARN",
            "full_chain_intact": ok,
            "verified_records": verified,
            "broken_count": len(broken),
            "first_broken_ids": broken[:20],
            "baseline_anchor": baseline_anchor,
            "message": (
                "审计全链完整"
                if ok
                else (
                    f"检测到 {len(broken)} 处历史/存量断点（只追加表不可改历史行）；已修复并发写链锁保证增量不分叉，"
                    f"可在升级后验收使用 --after-id {baseline_anchor['last_record_id'] if baseline_anchor else 0} "
                    "从基线锚点做增量校验，同时留存本报告记录历史断点"
                )
            ),
        }
    )

    # 6. 规模统计
    scale = {}
    for tbl in ("users", "cases", "clients", "audit_logs"):
        if _table_exists(db, tbl):
            cnt = _scalar_or_none(db, f"SELECT COUNT(*) FROM {tbl}")  # noqa: S608 内部固定表名
            scale[tbl] = int(cnt) if cnt is not None else None

    overall = (
        "BLOCK"
        if any(c["status"] == "BLOCK" for c in checks)
        else ("WARN" if any(c["status"] == "WARN" for c in checks) else "PASS")
    )
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "overall": overall,
        "dialect": dialect,
        "tenant_tables_count": len(load_tenant_tables()),
        "table_row_counts": scale,
        "checks": checks,
    }


def _table_exists(db: Session, table: str) -> bool:
    bind = db.get_bind()
    if bind is None:
        return False
    if bind.dialect.name == "postgresql":
        return bool(
            db.execute(
                text(
                    "SELECT 1 FROM information_schema.tables WHERE table_schema = current_schema() AND table_name = :t"
                ),
                {"t": table},
            ).first()
        )
    return bool(db.execute(text("SELECT 1 FROM sqlite_master WHERE type='table' AND name = :t"), {"t": table}).first())


def main() -> int:
    parser = argparse.ArgumentParser(description="生产升级 R4（0012）前只读预检")
    parser.add_argument("--database-url", default=None, help="可选覆盖连接串；默认读取应用配置（POSTGRES_*）")
    parser.add_argument("--api-workers", type=int, default=int(os.environ.get("API_WORKERS", "2")))
    parser.add_argument("--reserve-connections", type=int, default=30)
    parser.add_argument("--strict-warn", action="store_true", help="WARN 也以非零退出码结束")
    parser.add_argument("--out", default=None, help="JSON 报告输出路径")
    args = parser.parse_args()

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from backend.app.core.config import get_settings

    url = args.database_url or get_settings().database_url
    engine = create_engine(url, pool_pre_ping=True)
    SessionLocal = sessionmaker(bind=engine, autoflush=False)
    db = SessionLocal()
    try:
        report = run_preflight(db, api_workers=args.api_workers, reserve_connections=args.reserve_connections)
    finally:
        db.close()
        engine.dispose()

    text_out = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text_out, encoding="utf-8")
    print(text_out)
    if report["overall"] == "BLOCK":
        return 2
    if report["overall"] == "WARN" and args.strict_warn:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
