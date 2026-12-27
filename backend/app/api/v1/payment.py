"""支付 API（Alipay：下单 / 模拟支付 / 异步通知验签 / 订单查询）"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.v1.deps import require_perms
from backend.app.core.config import get_settings
from backend.app.core.utils import DomainError, gen_id
from backend.app.db.session import get_db
from backend.app.models import PaymentOrder, User
from backend.app.payment import alipay

router = APIRouter(tags=["支付"])


class OrderCreate(BaseModel):
    subject: str = Field(min_length=2, max_length=255)
    # 金额全程 Decimal（禁止二进制浮点误差，SPEC T-29）
    amount: Decimal = Field(gt=0, le=Decimal("10000000"), decimal_places=2, max_digits=12)
    case_id: str | None = None
    client_id: str | None = None


@router.post("/payment/orders", summary="创建支付订单")
def create_order(
    body: OrderCreate, user: User = Depends(require_perms("payment:write")), db: Session = Depends(get_db)
):
    order_no = f"ZJL-PAY-{datetime.now().strftime('%Y%m%d')}-{gen_id()[-8:].upper()}"
    order = PaymentOrder(
        id=gen_id("pay_"),
        order_no=order_no,
        case_id=body.case_id,
        client_id=body.client_id,
        subject=body.subject,
        amount=body.amount,
        status="pending",
        created_by=user.id,
    )
    db.add(order)
    db.flush()
    notify_url = f"{get_settings().public_base_url.rstrip('/')}/api/v1/payment/notify"
    form = alipay.build_pay_form(order_no, body.amount, body.subject, notify_url)
    db.commit()
    pay_url = form.get("pay_url")
    if form.get("mode") != "mock" and form.get("gateway"):
        pay_url = form["gateway"] + "?" + form["query"]
    return {
        "order_id": order.id,
        "order_no": order_no,
        "amount": f"{body.amount:.2f}",
        "status": order.status,
        "pay": form,
        "pay_url": pay_url,
    }


@router.get("/payment/orders", summary="订单列表")
def list_orders(
    status: str | None = None, user: User = Depends(require_perms("payment:read")), db: Session = Depends(get_db)
):
    stmt = select(PaymentOrder)
    if status:
        stmt = stmt.where(PaymentOrder.status == status)
    rows = db.execute(stmt.order_by(PaymentOrder.created_at.desc()).limit(200)).scalars().all()
    return {
        "items": [
            {
                "id": o.id,
                "order_no": o.order_no,
                "subject": o.subject,
                "amount": f"{o.amount:.2f}",
                "status": o.status,
                "trade_no": o.trade_no,
                "case_id": o.case_id,
                "client_id": o.client_id,
                "paid_at": o.paid_at.isoformat() if o.paid_at else None,
                "created_at": o.created_at.isoformat() if o.created_at else None,
            }
            for o in rows
        ]
    }


@router.post("/payment/orders/{order_no}/mock-pay", summary="模拟支付成功（仅 mock 模式；触发异步通知流程）")
def mock_pay(order_no: str, user: User = Depends(require_perms("payment:write")), db: Session = Depends(get_db)):
    if alipay.alipay_mode() != "mock":
        raise DomainError("仅 mock 模式可用模拟支付")
    order = db.execute(select(PaymentOrder).where(PaymentOrder.order_no == order_no)).scalar_one_or_none()
    if not order:
        raise DomainError("订单不存在")
    notify = alipay.mock_pay(order.order_no, float(order.amount))
    # 走与真实回调完全相同的验签+入账路径
    return _apply_notify(db, notify)


@router.post("/payment/notify", summary="支付宝异步通知（强制验签）")
async def notify(request: Request, db: Session = Depends(get_db)):
    data = dict(await request.form())
    if not alipay.verify_notify(data):
        # 验签失败：拒绝并留痕（不暴露细节）
        return "fail"
    return _apply_notify(db, data)


def _apply_notify(db: Session, data: dict) -> str:
    """通知入账：以我方订单表金额为准，幂等处理重复通知"""
    order = db.execute(
        select(PaymentOrder).where(PaymentOrder.order_no == data.get("out_trade_no", ""))
    ).scalar_one_or_none()
    if not order:
        return "fail"
    if order.status == "paid":
        return "success"  # 幂等：重复通知直接成功
    if data.get("trade_status") != "TRADE_SUCCESS":
        return "fail"
    # 金额校验：通知金额必须 >= 订单金额（分为单位比较，避免浮点误差）
    notify_amount = round(float(data.get("total_amount", 0)) * 100)
    order_amount = round(float(order.amount) * 100)
    if notify_amount < order_amount:
        return "fail"
    order.status = "paid"
    order.trade_no = data.get("trade_no")
    order.paid_at = datetime.utcnow()
    db.commit()
    return "success"
