"""审计哈希链根锚定测试（V3.0 R2-06 / SPEC SEC-02）"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

pytestmark = pytest.mark.unit

from backend.app.audit.anchor import create_anchor, verify_anchor_data, verify_anchor_file  # noqa: E402
from backend.app.audit.service import write_audit  # noqa: E402


def _seed_audit(db, n=3):
    for i in range(n):
        write_audit(db, action=f"TEST_ACTION_{i}", actor_id="usr_test", resource_type="test", detail={"i": i})
    db.commit()


class TestAuditAnchor:
    def test_create_and_verify_offline(self, db, tmp_path):
        _seed_audit(db, 3)
        anchor = create_anchor(db, out_dir=tmp_path, now=datetime(2026, 12, 28, tzinfo=UTC))
        assert anchor["chain_intact"] is True
        assert anchor["record_count"] >= 3
        assert anchor["last_record_hash"]
        path = tmp_path / "anchor_20261228.json"
        assert path.exists()
        result = verify_anchor_file(path)
        assert result["valid"] is True
        assert result["hash_valid"] is True
        assert result["signature_valid"] is True
        assert result["db_record_match"] is None
        assert result["db_chain_intact"] is None

    def test_verify_with_db_check(self, db, tmp_path):
        _seed_audit(db, 2)
        anchor = create_anchor(db, out_dir=tmp_path, now=datetime(2026, 12, 28, tzinfo=UTC))
        result = verify_anchor_data(anchor, db=db)
        assert result["valid"] is True
        assert result["db_record_match"] is True
        assert result["db_chain_intact"] is True

    def test_tamper_detected(self, db, tmp_path):
        _seed_audit(db, 2)
        create_anchor(db, out_dir=tmp_path, now=datetime(2026, 12, 28, tzinfo=UTC))
        path = tmp_path / "anchor_20261228.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["last_record_hash"] = "f" * 64
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        result = verify_anchor_file(path)
        assert result["valid"] is False
        assert result["hash_valid"] is False
        assert result["signature_valid"] is False

    def test_anchor_broken_chain_flag(self, db, tmp_path):
        _seed_audit(db, 1)
        from backend.app.models import AuditLog

        row = db.query(AuditLog).first()
        row.detail = "被篡改"  # 绕过只追加触发器（SQLite 单测验证完整性检测逻辑）
        db.commit()
        anchor = create_anchor(db, out_dir=tmp_path, now=datetime(2026, 12, 28, tzinfo=UTC))
        assert anchor["chain_intact"] is False
        assert anchor["broken_ids"]
