"""支付 API（Alipay：下单 / 模拟支付 / 异步通知验签 / 订单查询）"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.v1.deps import require_perms
from backend.app.audit.service import write_audit
from backend.app.core.config import get_settings
from backend.app.core.utils import DomainError, gen_id, utcnow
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
    invoice_title: str | None = Field(None, max_length=255)
    invoice_tax_no: str | None = Field(None, max_length=64)


class RefundRequest(BaseModel):
    amount: Decimal | None = Field(None, gt=0, le=Decimal("10000000"), decimal_places=2, max_digits=12)
    reason: str | None = Field(None, max_length=255)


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
        invoice_title=body.invoice_title,
        invoice_tax_no=body.invoice_tax_no,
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
                "refund_no": o.refund_no,
                "refund_amount": f"{o.refund_amount:.2f}" if o.refund_amount is not None else None,
                "refund_reason": o.refund_reason,
                "refunded_at": o.refunded_at.isoformat() if o.refunded_at else None,
                "closed_at": o.closed_at.isoformat() if o.closed_at else None,
                "invoice_title": o.invoice_title,
                "invoice_tax_no": o.invoice_tax_no,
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


@router.post("/payment/orders/{order_no}/close", summary="关闭待支付订单")
def close_order(
    order_no: str,
    request: Request,
    user: User = Depends(require_perms("payment:write")),
    db: Session = Depends(get_db),
):
    order = db.execute(select(PaymentOrder).where(PaymentOrder.order_no == order_no)).scalar_one_or_none()
    if not order:
        raise DomainError("订单不存在", code="PAYMENT_ORDER_NOT_FOUND")
    if order.status != "pending":
        raise DomainError("仅待支付订单可关单", code="PAYMENT_STATUS_INVALID")
    order.status = "closed"
    order.closed_at = utcnow()
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="PAYMENT_ORDER_CLOSED",
        resource_type="payment_order",
        resource_id=order.id,
        detail={"order_no": order.order_no},
    )
    db.commit()
    return {"order_no": order.order_no, "status": order.status, "closed_at": order.closed_at.isoformat()}


@router.post("/payment/orders/{order_no}/refund", summary="订单退款（原路退回；mock/沙箱/正式模式）")
def refund_order(
    order_no: str,
    body: RefundRequest,
    request: Request,
    user: User = Depends(require_perms("payment:write")),
    db: Session = Depends(get_db),
):
    order = db.execute(select(PaymentOrder).where(PaymentOrder.order_no == order_no)).scalar_one_or_none()
    if not order:
        raise DomainError("订单不存在", code="PAYMENT_ORDER_NOT_FOUND")
    if order.status != "paid":
        raise DomainError("仅已支付订单可退款", code="PAYMENT_STATUS_INVALID")
    if body.amount is not None and body.amount != order.amount:
        raise DomainError("当前仅支持全额退款", code="REFUND_AMOUNT_INVALID")
    refund_no = f"ZJL-RFD-{datetime.now().strftime('%Y%m%d')}-{gen_id()[-8:].upper()}"
    try:
        alipay.refund(order.order_no, order.trade_no or "", order.amount, refund_no, body.reason or "")
    except alipay.AlipayError as e:
        raise DomainError(f"退款失败: {e}", code="REFUND_FAILED") from e
    order.status = "refunded"
    order.refund_no = refund_no
    order.refund_amount = order.amount
    order.refund_reason = body.reason
    order.refunded_at = utcnow()
    write_audit(
        db,
        trace_id=getattr(request.state, "trace_id", None),
        actor_id=user.id,
        action="PAYMENT_ORDER_REFUNDED",
        resource_type="payment_order",
        resource_id=order.id,
        detail={"order_no": order.order_no, "refund_no": refund_no, "amount": f"{order.amount:.2f}"},
    )
    db.commit()
    return {
        "order_no": order.order_no,
        "status": order.status,
        "refund_no": order.refund_no,
        "refund_amount": f"{order.refund_amount:.2f}",
        "refunded_at": order.refunded_at.isoformat(),
    }


@router.get("/payment/reconcile", summary="支付日终对账（按日期汇总与异常检查）")
def reconcile(
    date: str,
    user: User = Depends(require_perms("payment:read")),
    db: Session = Depends(get_db),
):
    try:
        target = datetime.strptime(date, "%Y-%m-%d").date()
    except ValueError as e:
        raise DomainError("日期格式应为 YYYY-MM-DD", code="DATE_INVALID") from e
    rows = db.execute(select(PaymentOrder)).scalars().all()
    day_rows = [o for o in rows if ((o.paid_at or o.created_at) and (o.paid_at or o.created_at).date() == target)]
    paid = [o for o in day_rows if o.status in ("paid", "refunded")]
    refunded = [o for o in day_rows if o.status == "refunded"]
    pending = [o for o in day_rows if o.status == "pending"]
    closed = [o for o in day_rows if o.status == "closed"]
    paid_amount = sum((o.amount for o in paid), Decimal("0.00"))
    refunded_amount = sum((o.refund_amount or Decimal("0.00") for o in refunded), Decimal("0.00"))
    anomalies: list[str] = []
    for o in day_rows:
        if o.status in ("paid", "refunded") and not o.trade_no:
            anomalies.append(f"{o.order_no}: 已支付但缺少支付宝交易号")
        if o.status == "refunded" and not (o.refund_no and o.refund_amount is not None and o.refunded_at):
            anomalies.append(f"{o.order_no}: 退款记录字段不完整")
        if o.refund_amount is not None and o.refund_amount <= 0:
            anomalies.append(f"{o.order_no}: 退款金额异常")
    return {
        "date": target.isoformat(),
        "order_count": len(day_rows),
        "paid_count": len(paid),
        "paid_amount": f"{paid_amount:.2f}",
        "refunded_count": len(refunded),
        "refunded_amount": f"{refunded_amount:.2f}",
        "pending_count": len(pending),
        "closed_count": len(closed),
        "anomalies": anomalies,
        "matched": len(anomalies) == 0,
    }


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
    try:
        from backend.app.notify.service import notify_many, resolve_recipient_ids

        recipients = resolve_recipient_ids(
            db,
            user_ids=[order.created_by] if order.created_by else None,
            role_codes=["finance"],
        )
        notify_many(
            db,
            recipients,
            type="payment_succeeded",
            title=f"支付成功：{order.subject}"[:120],
            body=f"订单 {order.order_no} 已到账 {float(order.amount):.2f} 元。",
            link_url="/pay",
            dedup_key=f"payment_paid:{order.order_no}",
        )
    except Exception:  # noqa: BLE001, S110 通知失败不影响已入账回调结果
        pass
    return "success"
