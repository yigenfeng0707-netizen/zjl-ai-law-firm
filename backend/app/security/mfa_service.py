"""TOTP 多因素认证与恢复码（V3.0 R2-04 / SPEC SEC-01）

纯标准库实现（RFC 6238 / RFC 4226）：不新增三方依赖；密钥/恢复码由调用方加密后落库。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import time
from urllib.parse import quote

from backend.app.core.config import get_settings

TOTP_STEP_SECONDS = 30
TOTP_DIGITS = 6


def generate_secret() -> str:
    """生成 160-bit Base32 密钥（推荐 TOTP 密钥长度）。"""
    return base64.b32encode(os.urandom(20)).decode("ascii").rstrip("=")


def _decode_secret(secret: str) -> bytes:
    normalized = secret.strip().replace(" ", "").upper()
    padding = "=" * (-len(normalized) % 8)
    return base64.b32decode(normalized + padding, casefold=True)


def totp_code(secret: str, for_time: float | None = None, step: int = TOTP_STEP_SECONDS) -> str:
    """按 RFC 6238 生成 6 位 TOTP 动态码。"""
    counter = int((time.time() if for_time is None else for_time) // step)
    digest = hmac.new(_decode_secret(secret), struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(binary % (10**TOTP_DIGITS)).zfill(TOTP_DIGITS)


def verify_totp(
    secret: str | None,
    code: str | None,
    for_time: float | None = None,
    step: int = TOTP_STEP_SECONDS,
    valid_window: int = 1,
) -> bool:
    """校验 TOTP 动态码，允许前后各 1 个时间窗（±30s）容忍时钟偏差。"""
    if not secret or not code:
        return False
    normalized = str(code).strip().replace(" ", "")
    if len(normalized) != TOTP_DIGITS or not normalized.isdigit():
        return False
    now = time.time() if for_time is None else for_time
    for window in range(-valid_window, valid_window + 1):
        expected = totp_code(secret, for_time=now + window * step, step=step)
        if hmac.compare_digest(expected, normalized):
            return True
    return False


def build_otpauth_uri(secret: str, account_name: str, issuer: str | None = None) -> str:
    """生成 authenticator 应用可识别的 otpauth URI。"""
    issuer = issuer or get_settings().app_name
    label = quote(f"{issuer}:{account_name}", safe="")
    return (
        f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer, safe='')}"
        f"&algorithm=SHA1&digits={TOTP_DIGITS}&period={TOTP_STEP_SECONDS}"
    )


def generate_recovery_codes(count: int = 8) -> list[str]:
    """生成一次性恢复码（用于丢失身份验证器时登录/关闭 MFA）。"""
    return [f"{secrets.token_hex(2)}-{secrets.token_hex(3)}" for _ in range(count)]


def _recovery_digest(code: str) -> str:
    """恢复码只存 HMAC 摘要，不落明文；摘要绑定服务端 SECRET_KEY。"""
    normalized = code.strip().lower().replace(" ", "")
    key = get_settings().secret_key.encode("utf-8")
    return hmac.new(key, normalized.encode("utf-8"), hashlib.sha256).hexdigest()


def hash_recovery_codes(codes: list[str]) -> str:
    return json.dumps([_recovery_digest(c) for c in codes])


def consume_recovery_code(hashes_json: str | None, code: str | None) -> str | None:
    """核销一次性恢复码；命中则返回剩余哈希 JSON，未命中返回 None。"""
    if not hashes_json or not code:
        return None
    try:
        hashes = json.loads(hashes_json)
    except (TypeError, ValueError):
        return None
    target = _recovery_digest(code)
    if target not in hashes:
        return None
    remaining = list(hashes)
    remaining.remove(target)
    return json.dumps(remaining)
