"""R3-03 通知中心单元测试：站内信未读/跳转/去重/隔离、邮件重试退避、支付与管道事件钩子"""

from __future__ import annotations

import secrets
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.unit

from backend.app.core.config import get_settings  # noqa: E402
from backend.app.core.utils import utcnow  # noqa: E402
from backend.app.db.session import Base, engine, get_session_sync  # noqa: E402
from backend.app.main import create_app  # noqa: E402
from backend.app.models import (  # noqa: E402
    Notification,
    NotificationEmailDelivery,
    PaymentOrder,
    Role,
    User,
    UserRole,
)
from backend.app.notify.service import (  # noqa: E402
    notify_user,
    retry_email_delivery,
    send_pending_emails,
)


class _NonceClient:
    """包装 TestClient：每次请求自动刷新 X-Request-Nonce，避免测试间防重放拦截"""

    def __init__(self, c):
        self._c = c

    def request(self, method, url, **kw):
        h = dict(kw.pop("headers", {}) or {})
        h["X-Request-Nonce"] = secrets.token_hex(12)
        return self._c.request(method, url, headers=h, **kw)

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def post(self, url, **kw):
        return self.request("POST", url, **kw)

    def put(self, url, **kw):
        return self.request("PUT", url, **kw)


@pytest.fixture(scope="module")
def client():
    Base.metadata.create_all(engine)
    app = create_app()
    from backend.app.rbac.service import seed_rbac

    db = get_session_sync()
    try:
        seed_rbac(db)
    finally:
        db.close()
    with TestClient(app, base_url="http://testserver") as c:
        yield _NonceClient(c)


def _create_user(client: TestClient, username: str, roles: list[str]) -> tuple[dict, str]:
    r = client.post(
        "/api/v1/auth/register",
        json={"username": username, "password": "Password123!", "email": f"{username}@x.cn"},
    )
    assert r.status_code == 200, r.text
    tokens = r.json()
    db = get_session_sync()
    try:
        user = db.query(User).filter(User.username == username).one()
        db.query(UserRole).where(UserRole.user_id == user.id).delete()
        for rc in roles:
            role = db.query(Role).filter(Role.code == rc).one()
            db.add(UserRole(user_id=user.id, role_id=role.id))
        user.review_status = "approved"
        db.commit()
        uid = user.id
    finally:
        db.close()
    h = {"Authorization": f"Bearer {tokens['access_token']}", "X-Request-Nonce": secrets.token_hex(12)}
    return h, uid


class TestNotificationCenter:
    def test_in_app_unread_dedup_privacy_and_isolation(self, client):
        h_a, uid_a = _create_user(client, f"ntfa_{secrets.token_hex(3)}", ["lawyer"])
        h_b, _ = _create_user(client, f"ntfb_{secrets.token_hex(3)}", ["lawyer"])
        uniq = secrets.token_hex(6)

        db = get_session_sync()
        try:
            n1 = notify_user(
                db,
                recipient_id=uid_a,
                type="pending_review",
                title="新案件待终审",
                body="联系人电话 13812345678 请尽快处理",
                link_url="/cases/case_demo_1",
                dedup_key=f"dedup:{uniq}",
            )
            n2 = notify_user(
                db,
                recipient_id=uid_a,
                type="pending_review",
                title="新案件待终审（重复事件）",
                dedup_key=f"dedup:{uniq}",
            )
            assert n1.id == n2.id, "同一 dedup_key 不得重复生成通知"
            nid = n1.id
        finally:
            db.close()

        r = client.get("/api/v1/notifications/unread-count", headers=h_a)
        assert r.status_code == 200 and r.json()["unread_count"] == 1

        r = client.get("/api/v1/notifications", headers=h_a)
        items = r.json()["items"]
        assert r.json()["total"] == 1
        assert "13812345678" not in (items[0]["body"] or "")
        assert "138****5678" in items[0]["body"]
        assert items[0]["link_url"] == "/cases/case_demo_1"

        # 越权读取他人通知 → 404
        r = client.post(f"/api/v1/notifications/{nid}/read", headers=h_b)
        assert r.status_code == 404

        # 本人标记已读（幂等）与全部已读
        r = client.post(f"/api/v1/notifications/{nid}/read", headers=h_a)
        assert r.status_code == 200 and r.json()["is_read"] is True
        r = client.post("/api/v1/notifications/read-all", headers=h_a)
        assert r.status_code == 200
        assert client.get("/api/v1/notifications/unread-count", headers=h_a).json()["unread_count"] == 0

    def test_email_retry_backoff_and_manual_retry(self, client, monkeypatch):
        settings = get_settings()
        monkeypatch.setattr(settings, "notify_email_enabled", True)
        monkeypatch.setattr(settings, "smtp_host", "smtp.fake.local")
        monkeypatch.setattr(settings, "notify_email_max_attempts", 3)

        _, uid = _create_user(client, f"ntfe_{secrets.token_hex(3)}", ["lawyer"])
        db = get_session_sync()
        try:
            n = notify_user(
                db,
                recipient_id=uid,
                type="payment_succeeded",
                title="支付成功",
                email=True,
            )
            d = db.query(NotificationEmailDelivery).filter_by(notification_id=n.id).one()
            did = d.id

            # 第一次发送失败 → failed + 指数退避时间在未来
            def fail_tx(to, subject, body):
                raise RuntimeError("SMTP 连接超时（模拟）")

            res = send_pending_emails(db, transport=fail_tx)
            assert res["failed"] == 1 and res["sent"] == 0
            db.refresh(d)
            assert d.status == "failed" and d.attempts == 1
            assert d.next_retry_at is not None and d.last_error

            # 退避期内不会重复发送
            assert send_pending_emails(db, transport=fail_tx)["processed"] == 0

            # 到期重试成功
            d.next_retry_at = utcnow() - timedelta(minutes=1)
            db.commit()
            calls: list[tuple[str, str, str]] = []

            def ok_tx(to, subject, body):
                calls.append((to, subject, body))

            res = send_pending_emails(db, transport=ok_tx)
            assert res["sent"] == 1
            db.refresh(d)
            assert d.status == "sent" and d.sent_at is not None and len(calls) == 1

            # 耗尽 max_attempts 后的人工强制重发
            d.status = "failed"
            d.attempts = d.max_attempts
            d.next_retry_at = None
            db.commit()
            assert send_pending_emails(db, transport=ok_tx)["processed"] == 0
            retry_email_delivery(db, did, transport=ok_tx)
            db.refresh(d)
            assert d.status == "sent" and d.attempts == 1
        finally:
            db.close()

    def test_payment_and_pipeline_event_hooks(self):
        from backend.app.api.v1.payment import _apply_notify
        from backend.app.models import Case, Client

        uniq = secrets.token_hex(5)
        db = get_session_sync()
        try:
            # 造一个订单创建人与律师角色收件人
            u = User(
                username=f"payer_{uniq}",
                email=f"payer_{uniq}@x.cn",
                password_hash="x",
                is_active=True,
            )
            lawyer_role = db.query(Role).filter(Role.code == "lawyer").one()
            db.add(u)
            db.flush()
            db.add(UserRole(user_id=u.id, role_id=lawyer_role.id))
            order = PaymentOrder(
                order_no=f"ORD{uniq.upper()}",
                subject="法律顾问服务费",
                amount=200,
                status="pending",
                created_by=u.id,
            )
            db.add(order)
            db.commit()

            out = _apply_notify(
                db,
                {"out_trade_no": order.order_no, "trade_status": "TRADE_SUCCESS", "total_amount": "200.00"},
            )
            assert out == "success"
            rows = db.query(Notification).filter_by(dedup_key=f"payment_paid:{order.order_no}").all()
            assert len(rows) >= 1 and rows[0].type == "payment_succeeded"
            # 重复通知幂等，不再新增通知
            _apply_notify(
                db,
                {"out_trade_no": order.order_no, "trade_status": "TRADE_SUCCESS", "total_amount": "200.00"},
            )
            assert len(db.query(Notification).filter_by(dedup_key=f"payment_paid:{order.order_no}").all()) == len(rows)
        finally:
            db.close()

        # 管道待审/门禁失败降级通知
        from worker.tasks import _emit_pipeline_notifications

        cid = f"case_pipe_{uniq}"
        db = get_session_sync()
        try:
            c_row = Client(name_encrypted="enc", level="public")
            db.add(c_row)
            db.flush()
            db.add(Case(id=cid, case_no=f"ZJL-{uniq}", title="测试管道", client_id=c_row.id, level="public"))
            db.commit()
        finally:
            db.close()

        _emit_pipeline_notifications(cid, "awaiting_lawyer_review", {"lawyer_result": {"awaiting_review": True}}, f"trc_{uniq}")
        _emit_pipeline_notifications(cid, "degraded_to_human", {"degraded_to_human": True, "degrade_reason": "G06 引用未溯源"}, f"trc_{uniq}")

        db = get_session_sync()
        try:
            types = {
                n.type
                for n in db.query(Notification).filter_by(case_id=cid).all()
            }
            assert "pending_review" in types and "gate_failed" in types
        finally:
            db.close()
