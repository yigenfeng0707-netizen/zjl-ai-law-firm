"""
哈希链式审计日志（SPEC 1.4.2：全链路审计，100% 留痕不可篡改；SPEC 1.5：留存 90 天以上）

机制：
- 每条记录 record_hash = sha256(prev_hash || actor || action || resource || result || detail || created_at)
- prev_hash 指向上一条；首条 prev_hash = sha256("GENESIS")
- 应用层只 INSERT；UPDATE/DELETE 由数据库触发器拒绝（迁移中创建，SQLite 单测跳过）
- verify_chain() 可供监管核查导出时验证完整性
"""

from __future__ import annotations

import hashlib
import json

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.core.utils import gen_id, utcnow
from backend.app.crypto.service import sanitize_for_log
from backend.app.models import AuditLog

GENESIS = hashlib.sha256(b"ZJL-AUDIT-GENESIS-V1").hexdigest()


def normalize_ts(dt) -> str:
    """哈希链规范时间串：统一 UTC naive isoformat，避免时区在存储层丢失导致哈希不一致"""
    from datetime import UTC, datetime

    if isinstance(dt, datetime):
        if dt.tzinfo is not None:
            dt = dt.astimezone(UTC).replace(tzinfo=None)
        return dt.isoformat()
    return str(dt) if dt else None


def compute_record_hash(prev_hash: str, payload: dict) -> str:
    """确定性哈希：字段排序后拼接，防篡改且可复算"""
    canonical = json.dumps(
        {
            "prev_hash": prev_hash,
            "trace_id": payload.get("trace_id"),
            "actor_id": payload.get("actor_id"),
            "action": payload.get("action"),
            "resource_type": payload.get("resource_type"),
            "resource_id": payload.get("resource_id"),
            "result": payload.get("result"),
            "detail": payload.get("detail"),
            "created_at": normalize_ts(payload.get("created_at")),
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def write_audit(db: Session, **fields) -> AuditLog:
    """写入一条审计日志（哈希链接）；字段说明见 AuditLog 模型

    必填：action；result 默认 success；detail 自动脱敏
    """
    action = fields.get("action")
    if not action:
        raise ValueError("audit action 必填")

    def _clip(v, n: int) -> str | None:
        if v is None:
            return None
        s = str(v)
        return s if len(s) <= n else s[:n]

    payload = {
        # 按 PG varchar 列宽裁剪，防长 URL/UA 触发 StringDataRightTruncation 导致审计漏记（完整路径在 request_path）
        "trace_id": _clip(fields.get("trace_id") or gen_id("trc_"), 64),
        "actor_id": _clip(fields.get("actor_id"), 64),
        "actor_role": _clip(fields.get("actor_role"), 32),
        "action": _clip(action, 64),
        "resource_type": _clip(fields.get("resource_type"), 32),
        "resource_id": _clip(fields.get("resource_id"), 64),
        "ip": _clip(fields.get("ip"), 64),
        "user_agent": _clip(fields.get("user_agent"), 255),
        "request_path": _clip(fields.get("request_path"), 255),
        "request_method": _clip(fields.get("request_method"), 16),
        "result": _clip(fields.get("result") or "success", 16),
        "detail": _stringify(sanitize_for_log(fields.get("detail"))),
        "data_level": fields.get("data_level"),
        "created_at": normalize_ts(fields.get("created_at") or utcnow()),
    }

    # 并发写链串行化：PG 下持事务级咨询锁至提交（会话内可重入，同一会话可多次写链），
    # 防多 worker/线程同时读到同一链尾造成 prev_hash 分叉（R4-03 压测实测 44,657 条中出现 11,859 个分叉）。
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        from sqlalchemy import text as _text

        db.execute(_text("SELECT pg_advisory_xact_lock(hashtext('zjl_audit_chain_global'))"))

    # 获取链尾哈希（全局单链跨租户连续，归属列仅作标记）
    last = db.execute(
        select(AuditLog.record_hash).order_by(AuditLog.id.desc()).limit(1).execution_options(skip_tenant_filter=True)
    ).first()
    prev_hash = last[0] if last else GENESIS

    record_hash = compute_record_hash(prev_hash, payload)
    from datetime import datetime as _dt

    created_val = payload["created_at"]
    log = AuditLog(
        prev_hash=prev_hash,
        record_hash=record_hash,
        created_at=_dt.fromisoformat(created_val) if created_val else None,
        **{k: v for k, v in payload.items() if k != "created_at"},
    )
    db.add(log)
    db.flush()
    return log


def _stringify(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


def verify_chain(
    db: Session,
    limit: int | None = None,
    *,
    after_id: int = 0,
    batch_size: int = 1000,
) -> tuple[bool, int, list[int]]:
    """校验哈希链完整性（监管核查导出用）。返回 (是否完整, 校验条数, 断点id列表)。

    - 默认全链严格校验（after_id=0），与历史口径一致；流式按主键游标分批读取，避免百万级审计全量加载内存。
    - after_id > 0 用于“历史存量分叉已锚定登记后，仅校验基线点之后新增段”：起始 prev_hash 取
      id <= after_id 的最后一行 record_hash（若不存在则用 GENESIS），返回条数为 id > after_id 的已校验行数。
      该模式不掩盖历史断点，调用方应同时展示全链严格结果与增量段结果。
    """
    if batch_size < 1:
        batch_size = 1000
    prev_hash = GENESIS
    cursor = 0
    if after_id > 0:
        anchor_row = db.execute(
            select(AuditLog.id, AuditLog.record_hash)
            .where(AuditLog.id <= after_id)
            .order_by(AuditLog.id.desc())
            .limit(1)
            .execution_options(skip_tenant_filter=True)
        ).first()
        if anchor_row is not None:
            prev_hash = anchor_row[1]
        cursor = after_id

    # 只 SELECT 哈希计算涉及的固定列（不 SELECT tenant_id 等后加列），使升级前预检（如 0011 无 tenant_id 库）也能直接调用
    hash_cols = (
        AuditLog.id,
        AuditLog.trace_id,
        AuditLog.actor_id,
        AuditLog.action,
        AuditLog.resource_type,
        AuditLog.resource_id,
        AuditLog.result,
        AuditLog.detail,
        AuditLog.prev_hash,
        AuditLog.record_hash,
        AuditLog.created_at,
    )

    broken: list[int] = []
    verified = 0
    while True:
        remaining = None if limit is None else limit - verified
        if remaining is not None and remaining <= 0:
            break
        page_limit = batch_size if remaining is None else min(batch_size, remaining)
        rows = db.execute(
            select(*hash_cols)
            .where(AuditLog.id > cursor)
            .order_by(AuditLog.id.asc())
            .limit(page_limit)
            .execution_options(skip_tenant_filter=True)
        ).all()
        if not rows:
            break
        for row in rows:
            payload = {
                "trace_id": row.trace_id,
                "actor_id": row.actor_id,
                "action": row.action,
                "resource_type": row.resource_type,
                "resource_id": row.resource_id,
                "result": row.result,
                "detail": row.detail,
                "created_at": normalize_ts(row.created_at),
            }
            expected = compute_record_hash(prev_hash, payload)
            if row.prev_hash != prev_hash or row.record_hash != expected:
                broken.append(row.id)
            prev_hash = row.record_hash
            cursor = row.id
            verified += 1
        if len(rows) < page_limit:
            break
    return (len(broken) == 0, verified, broken)


def query_audit(
    db: Session,
    *,
    actor_id: str | None = None,
    action: str | None = None,
    resource_id: str | None = None,
    offset: int = 0,
    limit: int = 100,
):
    stmt = select(AuditLog).order_by(AuditLog.id.desc())
    if actor_id:
        stmt = stmt.where(AuditLog.actor_id == actor_id)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if resource_id:
        stmt = stmt.where(AuditLog.resource_id == resource_id)
    stmt = stmt.offset(offset).limit(limit)
    return db.execute(stmt).scalars().all()


def audit_stats(db: Session) -> dict:
    """审计摘要（合规看板用）"""
    total = db.execute(select(func.count(AuditLog.id))).scalar() or 0
    denied = db.execute(select(func.count(AuditLog.id)).where(AuditLog.result == "denied")).scalar() or 0
    return {"total": total, "denied": denied}


INSERT_ONLY_TRIGGER_PG = """
-- SPEC 1.4.2：审计日志 INSERT ONLY，禁止 UPDATE/DELETE（不可篡改）
CREATE OR REPLACE FUNCTION zjl_audit_immutable() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'audit_logs 为只追加表，禁止 % 操作', TG_OP;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_audit_no_update ON audit_logs;
CREATE TRIGGER trg_audit_no_update BEFORE UPDATE ON audit_logs
    FOR EACH ROW EXECUTE FUNCTION zjl_audit_immutable();

DROP TRIGGER IF EXISTS trg_audit_no_delete ON audit_logs;
CREATE TRIGGER trg_audit_no_delete BEFORE DELETE ON audit_logs
    FOR EACH ROW EXECUTE FUNCTION zjl_audit_immutable();
"""
