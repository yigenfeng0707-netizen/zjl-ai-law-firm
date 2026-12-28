"""审计哈希链根锚定（V3.0 R2-06 / SPEC SEC-02）

用途：
- 每日对审计哈希链做全量校验，生成包含链尾哈希/条数/校验结果的锚定文件；
- 锚定文件使用 HMAC-SHA256 签名，可离线验签并可与数据库链尾回查；
- 可选复制到 AUDIT_ANCHOR_REMOTE_DIR（独立存储/WORM 挂载点）。

命令：
    python -m backend.app.audit.anchor create [--out-dir DIR]
    python -m backend.app.audit.anchor verify FILE [--db-check]
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.audit.service import normalize_ts, verify_chain
from backend.app.core.config import get_settings
from backend.app.models import AuditLog


def _canonical(payload: dict) -> str:
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def _sign(payload: dict) -> str:
    """对规范化 JSON 的 SHA256 再做 HMAC-SHA256（与审计导出包同口径）。"""
    digest = hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()
    return hmac.new(get_settings().secret_key.encode("utf-8"), digest.encode("utf-8"), hashlib.sha256).hexdigest()


def create_anchor(db: Session, out_dir: str | Path | None = None, now: datetime | None = None) -> dict:
    """生成当日审计链根锚定文件并返回完整锚定内容。"""
    settings = get_settings()
    out = Path(out_dir or settings.audit_anchor_dir)
    out.mkdir(parents=True, exist_ok=True)
    now = now or datetime.now(UTC)
    ok, verified, broken = verify_chain(db)
    last = db.execute(
        select(AuditLog.id, AuditLog.record_hash, AuditLog.created_at)
        .order_by(AuditLog.id.desc())
        .limit(1)
        .execution_options(skip_tenant_filter=True)
    ).first()

    anchor: dict = {
        "version": "1.0",
        "created_at": now.isoformat(),
        "date": now.date().isoformat(),
        "chain_intact": bool(ok),
        "record_count": int(verified),
        "broken_ids": broken[:20],
        "last_record_id": int(last[0]) if last else None,
        "last_record_hash": last[1] if last else None,
        "last_record_at": normalize_ts(last[2]) if last else None,
        "signature_algorithm": "HMAC-SHA256",
    }
    anchor["anchor_sha256"] = hashlib.sha256(_canonical(anchor).encode("utf-8")).hexdigest()
    anchor["signature"] = _sign(anchor)

    path = out / f"anchor_{now.strftime('%Y%m%d')}.json"
    path.write_text(json.dumps(anchor, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")

    remote_dir = settings.audit_anchor_remote_dir.strip()
    if remote_dir:
        remote = Path(remote_dir)
        remote.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, remote / path.name)
    anchor["_file"] = str(path)
    return anchor


def verify_anchor_data(anchor: dict, db: Session | None = None) -> dict:
    """校验锚定文件签名与摘要；传入 db 时回查数据库链尾记录。"""
    signature = anchor.get("signature")
    digest = anchor.get("anchor_sha256")
    base = {k: v for k, v in anchor.items() if k not in ("signature", "_file")}
    unsigned = {k: v for k, v in base.items() if k != "anchor_sha256"}
    expected_digest = hashlib.sha256(_canonical(unsigned).encode("utf-8")).hexdigest()
    hash_valid = bool(digest) and hmac.compare_digest(expected_digest, str(digest))
    expected_signature = _sign(base)
    signature_valid = bool(signature) and hmac.compare_digest(expected_signature, str(signature))

    db_match: bool | None = None
    chain_valid: bool | None = None
    if db is not None:
        last_id = anchor.get("last_record_id")
        if last_id is None:
            db_match = (
                db.execute(
                    select(AuditLog.id).order_by(AuditLog.id.desc()).limit(1).execution_options(skip_tenant_filter=True)
                ).first()
                is None
            )
        else:
            row = db.execute(
                select(AuditLog.record_hash).where(AuditLog.id == last_id).execution_options(skip_tenant_filter=True)
            ).first()
            db_match = bool(row) and hmac.compare_digest(str(row[0]), str(anchor.get("last_record_hash") or ""))
        chain_valid, _, _ = verify_chain(db)

    valid = hash_valid and signature_valid and (db_match is not False) and (chain_valid is not False)
    return {
        "valid": valid,
        "hash_valid": hash_valid,
        "signature_valid": signature_valid,
        "db_record_match": db_match,
        "db_chain_intact": chain_valid,
    }


def verify_anchor_file(path: str | Path, db: Session | None = None) -> dict:
    anchor = json.loads(Path(path).read_text(encoding="utf-8"))
    return verify_anchor_data(anchor, db=db)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="审计哈希链根锚定")
    sub = parser.add_subparsers(dest="command", required=True)
    p_create = sub.add_parser("create", help="生成当日锚定文件")
    p_create.add_argument("--out-dir", default=None)
    p_verify = sub.add_parser("verify", help="离线/联库校验锚定文件")
    p_verify.add_argument("file")
    p_verify.add_argument("--db-check", action="store_true", help="同时回查数据库链尾")
    args = parser.parse_args(argv)

    if args.command == "create":
        from backend.app.db.session import get_session_sync

        db = get_session_sync()
        try:
            anchor = create_anchor(db, out_dir=args.out_dir)
        finally:
            db.close()
        print(json.dumps(anchor, ensure_ascii=False, indent=2))
        return 0 if anchor.get("chain_intact") else 2

    db = None
    if args.db_check:
        from backend.app.db.session import get_session_sync

        db = get_session_sync()
    try:
        result = verify_anchor_file(args.file, db=db)
    finally:
        if db is not None:
            db.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("valid") else 1


if __name__ == "__main__":
    raise SystemExit(main())
