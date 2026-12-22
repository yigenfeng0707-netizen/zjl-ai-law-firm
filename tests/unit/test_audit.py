"""哈希链审计日志单元测试（SPEC 1.4.2 全链路审计不可篡改）"""

import pytest

pytestmark = pytest.mark.unit

from backend.app.audit.service import GENESIS, compute_record_hash, verify_chain, write_audit  # noqa: E402
from backend.app.models import AuditLog  # noqa: E402


def _payload(i: int = 1, prev=GENESIS) -> dict:
    return {
        "trace_id": f"trc_{i}",
        "actor_id": f"usr_{i}",
        "action": "CASE_READ",
        "resource_type": "case",
        "resource_id": f"case_{i}",
        "result": "success",
        "detail": None,
        "created_at": "2026-12-21T00:00:00+00:00",
    }


class TestHashChain:
    def test_chain_builds_and_verifies(self, db):
        write_audit(db, action="LOGIN_SUCCESS", actor_id="usr_1")
        write_audit(db, action="CASE_CREATE", actor_id="usr_1", resource_type="case", resource_id="case_1")
        write_audit(db, action="CASE_READ", actor_id="usr_2", resource_type="case", resource_id="case_1", result="denied")
        db.commit()

        ok, verified, broken = verify_chain(db)
        assert verified == 3
        assert ok, f"哈希链应完整，断点: {broken}"

    def test_hash_determinism(self):
        p = _payload()
        assert compute_record_hash(GENESIS, p) == compute_record_hash(GENESIS, p)

    def test_tamper_detected(self, db):
        write_audit(db, action="CASE_CREATE", actor_id="usr_x", detail={"note": "原始"})
        db.commit()
        # 直接改库（模拟攻击）：detail 变化但 record_hash 未更新 → 校验必须失败
        log = db.query(AuditLog).first()
        log.detail = '{"note": "篡改后"}'
        db.commit()
        ok, _, broken = verify_chain(db)
        assert not ok
        assert broken

    def test_denied_action_recorded(self, db):
        """越权拦截必须留痕（result=denied）"""
        write_audit(db, action="CASE_ACCESS_DENIED", actor_id="usr_y", result="denied", detail={"case_id": "case_z"})
        db.commit()
        row = db.query(AuditLog).filter(AuditLog.action == "CASE_ACCESS_DENIED").one()
        assert row.result == "denied"

    def test_detail_desensitized(self, db):
        write_audit(db, action="LOGIN_FAIL", actor_id="usr_z", detail={"phone": "13812345678"})
        db.commit()
        row = db.query(AuditLog).filter(AuditLog.action == "LOGIN_FAIL").one()
        assert "13812345678" not in (row.detail or "")

    def test_action_required(self, db):
        with pytest.raises(ValueError):
            write_audit(db)
