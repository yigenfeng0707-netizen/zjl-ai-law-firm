"""支付关单/退款/对账/发票字段测试（V3.0 R2-08）"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.unit

from backend.app.db.session import Base, engine  # noqa: E402
from backend.app.main import create_app  # noqa: E402


@pytest.fixture(autouse=True)
def _force_mock_alipay(monkeypatch):
    """单测不请求真实支付宝（本地 .env 可能配置了沙箱/正式商户密钥）"""
    from backend.app.payment import alipay

    monkeypatch.setattr(alipay, "alipay_mode", lambda: "mock")


@pytest.fixture(scope="module")
def client():
    Base.metadata.create_all(engine)
    app = create_app()
    from backend.app.db.session import get_session_sync
    from backend.app.rbac.service import seed_rbac

    db = get_session_sync()
    try:
        seed_rbac(db)
    finally:
        db.close()
    return TestClient(app, base_url="http://testserver")


def _register_admin(client, username: str) -> dict:
    r = client.post(
        "/api/v1/auth/register",
        json={"username": username, "password": "Password123!", "email": f"{username}@x.cn"},
    )
    assert r.status_code == 200, r.text
    tokens = r.json()
    from backend.app.db.session import get_session_sync
    from backend.app.models import Role, User, UserRole

    db = get_session_sync()
    try:
        user = db.query(User).filter(User.username == username).one()
        finance = db.query(Role).filter(Role.code == "finance").one()
        if not db.query(UserRole).filter(UserRole.user_id == user.id, UserRole.role_id == finance.id).first():
            db.add(UserRole(user_id=user.id, role_id=finance.id))
            db.commit()
    finally:
        db.close()
    return tokens


def _h(tokens: dict) -> dict:
    return {"Authorization": f"Bearer {tokens['access_token']}", "X-Request-Nonce": secrets.token_hex(12)}


def _create_order(client, tokens, amount="199.99", subject="法律服务费"):
    r = client.post(
        "/api/v1/payment/orders",
        headers=_h(tokens),
        json={"subject": subject, "amount": amount, "invoice_title": "测试公司", "invoice_tax_no": "91110000TEST"},
    )
    assert r.status_code == 200, r.text
    return r.json()


class TestPaymentClosure:
    def test_close_pending_order(self, client):
        tokens = _register_admin(client, f"pay_close_{secrets.token_hex(3)}")
        order = _create_order(client, tokens)
        r = client.post(f"/api/v1/payment/orders/{order['order_no']}/close", headers=_h(tokens))
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "closed"
        # 已关闭订单不可再次关单/退款
        r = client.post(f"/api/v1/payment/orders/{order['order_no']}/close", headers=_h(tokens))
        assert r.status_code == 400

    def test_mock_pay_refund_and_reconcile(self, client):
        tokens = _register_admin(client, f"pay_refund_{secrets.token_hex(3)}")
        order = _create_order(client, tokens, amount="0.30")
        r = client.post(f"/api/v1/payment/orders/{order['order_no']}/mock-pay", headers=_h(tokens))
        assert r.status_code == 200
        assert r.json() == "success"

        # 非全额退款被拒
        r = client.post(
            f"/api/v1/payment/orders/{order['order_no']}/refund",
            headers=_h(tokens),
            json={"amount": "0.10"},
        )
        assert r.status_code == 400

        r = client.post(
            f"/api/v1/payment/orders/{order['order_no']}/refund",
            headers=_h(tokens),
            json={"reason": "客户申请退款"},
        )
        assert r.status_code == 200, r.text
        result = r.json()
        assert result["status"] == "refunded"
        assert result["refund_amount"] == "0.30"
        assert result["refund_no"].startswith("ZJL-RFD-")

        # 已退款订单不可重复退款
        r = client.post(
            f"/api/v1/payment/orders/{order['order_no']}/refund",
            headers=_h(tokens),
            json={},
        )
        assert r.status_code == 400

        today = datetime.now(UTC).date().isoformat()
        r = client.get(f"/api/v1/payment/reconcile?date={today}", headers=_h(tokens))
        assert r.status_code == 200, r.text
        summary = r.json()
        assert summary["matched"] is True
        assert summary["refunded_amount"] == "0.30"
        assert summary["anomalies"] == []
