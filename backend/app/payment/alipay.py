"""Alipay 支付模块（SPEC 阶段四）

协议：RSA2(SHA256withRSA) 签名 / 验签，网关接口对齐支付宝开放平台。
模式：
- mock（默认）：无商户密钥时自动启用，模拟支付成功回调（本地演示/联调）
- sandbox：配置 ALIPAY_* 沙箱密钥后走沙箱网关
- production：配置正式密钥后上线（需商户签约）

安全铁律：回调必须验签；金额以我方订单表为准，不信任通知报文金额。
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
import uuid
from urllib.parse import urlencode

from backend.app.core.config import get_settings


class AlipayError(Exception):
    pass


def _settings():
    return get_settings()


def alipay_mode() -> str:
    s = _settings()
    if s.alipay_app_private_key:
        return "sandbox" if s.alipay_sandbox else "production"
    return "mock"


# ================= RSA2 签名/验签 =================


def rsa2_sign(content: str, private_key_pem: str) -> str:
    """SHA256withRSA 签名（支付宝规范）"""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    key = serialization.load_pem_private_key(private_key_pem.encode(), password=None)
    sig = key.sign(content.encode("utf-8"), padding.PKCS1v15(), hashes.SHA256())
    return base64.b64encode(sig).decode()


def rsa2_verify(content: str, signature_b64: str, public_key_pem: str) -> bool:
    """验签：任何第三方伪造的通知都会在此被拦截"""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    key = serialization.load_pem_public_key(public_key_pem.encode())
    try:
        key.verify(
            base64.b64decode(signature_b64),
            content.encode("utf-8"),
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
        return True
    except Exception:
        return False


def _sign_params(params: dict, private_key_pem: str) -> dict:
    """按支付宝规则签名：ASCII 排序 → 拼接 → RSA2 → 挂 sign 字段"""
    filtered = {k: v for k, v in params.items() if v not in (None, "")}
    content = "&".join(f"{k}={filtered[k]}" for k in sorted(filtered))
    sign = rsa2_sign(content, private_key_pem)
    return {**filtered, "sign": sign, "sign_type": "RSA2"}


# ================= 业务接口 =================


def build_pay_form(order_no: str, amount: float, subject: str, notify_url: str) -> dict:
    """构造支付参数。mock 模式返回模拟收银台参数；真实模式返回跳转网关参数。"""
    mode = alipay_mode()
    s = _settings()
    if mode == "mock":
        return {
            "mode": "mock",
            "order_no": order_no,
            "amount": f"{amount:.2f}",
            "subject": subject,
            "pay_url": f"/pay/mock?order_no={order_no}",  # 本地模拟收银台
        }
    biz = json.dumps(
        {
            "out_trade_no": order_no,
            "total_amount": f"{amount:.2f}",
            "subject": subject,
            "product_code": "FAST_INSTANT_TRADE_PAY",
        },
        ensure_ascii=False,
    )
    gateway = (
        "https://openapi-sandbox.dl.alipaydev.com/gateway.do"
        if mode == "sandbox"
        else "https://openapi.alipay.com/gateway.do"
    )
    params = _sign_params(
        {
            "app_id": s.alipay_app_id,
            "method": "alipay.trade.page.pay",
            "format": "JSON",
            "charset": "utf-8",
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "version": "1.0",
            "notify_url": notify_url,
            "biz_content": biz,
        },
        s.alipay_app_private_key,
    )
    return {"mode": mode, "gateway": gateway, "query": urlencode(params)}


def verify_notify(data: dict) -> bool:
    """异步通知验签（铁律：未过验签的回调一律拒绝）"""
    mode = alipay_mode()
    if mode == "mock":
        return data.get("mock_token") == _mock_token()
    s = _settings()
    sign = data.pop("sign", "")
    data.pop("sign_type", None)
    content = "&".join(f"{k}={data[k]}" for k in sorted(data) if data[k] not in (None, ""))
    return rsa2_verify(content, sign, s.alipay_public_key)


def _mock_token() -> str:
    s = _settings()
    return s.alipay_mock_token or "mock-" + hashlib.sha256((s.secret_key + "alipay-mock").encode()).hexdigest()[:16]


def mock_pay(order_no: str, amount: float) -> dict:
    """模拟支付宝异步通知报文（本地演示用，带 mock_token 防伪造）"""
    return {
        "out_trade_no": order_no,
        "trade_no": f"MOCK{uuid.uuid4().hex[:24].upper()}",
        "trade_status": "TRADE_SUCCESS",
        "total_amount": f"{amount:.2f}",
        "mock_token": _mock_token(),
    }


def refund(order_no: str, trade_no: str, amount, refund_no: str, reason: str = "") -> dict:
    """发起退款（mock 直接成功；真实模式调用 alipay.trade.refund 并校验响应码）。"""
    mode = alipay_mode()
    if mode == "mock":
        return {
            "mode": "mock",
            "refund_no": refund_no,
            "status": "refunded",
            "refund_amount": f"{amount:.2f}",
            "out_trade_no": order_no,
            "trade_no": trade_no,
            "mock_token": _mock_token(),
        }

    import httpx

    s = _settings()
    gateway = (
        "https://openapi-sandbox.dl.alipaydev.com/gateway.do"
        if mode == "sandbox"
        else "https://openapi.alipay.com/gateway.do"
    )
    biz = json.dumps(
        {
            "out_trade_no": order_no,
            "trade_no": trade_no,
            "refund_amount": f"{amount:.2f}",
            "out_request_no": refund_no,
            "refund_reason": reason or "用户申请退款",
        },
        ensure_ascii=False,
    )
    params = _sign_params(
        {
            "app_id": s.alipay_app_id,
            "method": "alipay.trade.refund",
            "format": "JSON",
            "charset": "utf-8",
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "version": "1.0",
            "biz_content": biz,
        },
        s.alipay_app_private_key,
    )
    try:
        resp = httpx.post(gateway, data=params, timeout=20)
        resp.raise_for_status()
        body = resp.json()
    except Exception as e:  # noqa: BLE001
        raise AlipayError(f"支付宝退款请求失败: {type(e).__name__}") from e
    result = body.get("alipay_trade_refund_response", {})
    if result.get("code") != "10000":
        raise AlipayError(f"支付宝退款失败: {result.get('sub_msg') or result.get('msg') or 'unknown'}")
    return {"mode": mode, "refund_no": refund_no, "status": "refunded", "raw": result}
