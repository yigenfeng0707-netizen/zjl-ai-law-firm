"""
加密与脱敏层（SPEC 1.5 安全&数据生产级SPEC）

- AES-256-Fernet 字段级加密：身份证、合同原文、企业涉密信息全程加密存储
- 密钥轮换：新密钥加密、旧密钥只读解密，平滑切换
- 脱敏工具：日志/响应中的敏感字段按规则掩码
- 三级数据分级：公开/内部/涉密，涉密禁止公域外流（铁律⑥）
"""

from __future__ import annotations

import base64
import hashlib
import re
import threading
from typing import Any

from cryptography.fernet import Fernet, MultiFernet

from backend.app.core.config import get_settings

_LOCK = threading.Lock()


class KeyManager:
    """字段加密密钥管理（支持轮换）"""

    def __init__(self) -> None:
        self._primary: Fernet | None = None
        self._multi: MultiFernet | None = None
        self._keys: list[Fernet] = []

    def _bootstrap(self) -> None:
        settings = get_settings()
        keys: list[Fernet] = []
        if settings.field_enc_key:
            keys.append(Fernet(self._normalize_key(settings.field_enc_key)))
        else:
            if settings.is_production:
                raise ValueError("生产环境 FIELD_ENC_KEY 必须显式配置")
            # 开发环境自动生成一次（进程内有效；重启变化仅影响开发）
            keys.append(Fernet(Fernet.generate_key()))
        # ROtation keys via ROTATING_FIELD_ENC_KEYS (comma separated)
        rotating = _env_list("ROTATING_FIELD_ENC_KEYS")
        for k in rotating:
            keys.append(Fernet(self._normalize_key(k)))
        self._primary = keys[0]
        self._keys = keys
        self._multi = MultiFernet(keys)

    @staticmethod
    def _normalize_key(raw: str) -> bytes:
        """Fernet 需要 32 字节的 urlsafe base64 编码串（44 字符），不是解码后的字节。

        接受：合法的 base64 32 字节密钥；或任意口令（sha256 派生后再 base64）。
        """
        raw = raw.strip()
        try:
            decoded = base64.urlsafe_b64decode(raw.encode())
            if len(decoded) == 32:
                return raw.encode()
        except Exception:  # noqa: S110 非标准密钥按原始口令哈希兜底
            pass
        return base64.urlsafe_b64encode(hashlib.sha256(raw.encode()).digest())

    @property
    def primary(self) -> Fernet:
        with _LOCK:
            if self._primary is None:
                self._bootstrap()
            return self._primary  # type: ignore[return-value]

    @property
    def multi(self) -> MultiFernet:
        with _LOCK:
            if self._multi is None:
                self._bootstrap()
            return self._multi  # type: ignore[return-value]

    def rotate(self, new_key: str) -> None:
        """密钥轮换：新密钥置为主密钥，旧密钥保留用于解密"""
        f = Fernet(self._normalize_key(new_key))
        with _LOCK:
            self._primary = f
            self._keys = [f, *self._keys]
            self._multi = MultiFernet(self._keys)


def _env_list(name: str) -> list[str]:
    import os

    raw = os.getenv(name, "")
    return [x.strip() for x in raw.split(",") if x.strip()]


key_manager = KeyManager()


# ================= 字段加密 =================


def encrypt_field(plaintext: str | None) -> str | None:
    """涉密字段加密入库；None 透传（数据库 NULL 语义）"""
    if plaintext is None:
        return None
    return key_manager.primary.encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_field(ciphertext: str | None) -> str | None:
    """解密；MultiFernet 自动尝试历史密钥（轮换兼容）"""
    if ciphertext is None:
        return None
    return key_manager.multi.decrypt(ciphertext.encode("utf-8")).decode("utf-8")


# ================= 脱敏 =================

_ID_CARD_RE = re.compile(r"\d{17}[\dXx]")
_PHONE_RE = re.compile(r"1[3-9]\d{9}")
_BANK_RE = re.compile(r"\d{16,19}")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def mask_id_card(value: str) -> str:
    """身份证：保留首4尾4"""
    if len(value) < 10:
        return "*" * len(value)
    return f"{value[:4]}{'*' * (len(value) - 8)}{value[-4:]}"


def mask_phone(value: str) -> str:
    """手机号：138****1234"""
    if len(value) < 7:
        return "*" * len(value)
    return f"{value[:3]}****{value[-4:]}"


def mask_bank(value: str) -> str:
    """银行卡：尾4位"""
    return f"****{'*' * max(len(value) - 8, 0)}{value[-4:]}" if len(value) > 4 else "*" * len(value)


def mask_email(value: str) -> str:
    name, _, domain = value.partition("@")
    return f"{name[:1]}***@{domain}" if domain else f"{name[:1]}***"


def mask_name(value: str) -> str:
    """姓名：张*三（首尾保留）"""
    if len(value) <= 1:
        return value
    if len(value) == 2:
        return f"{value[0]}*"
    return f"{value[0]}{'*' * (len(value) - 2)}{value[-1]}"


def desensitize(text: str | None) -> str | None:
    """对自由文本做批量脱敏（日志、审计 detail、AI 提示词前的清洗）"""
    if not text:
        return text
    text = _ID_CARD_RE.sub(lambda m: mask_id_card(m.group(0)), text)
    text = _PHONE_RE.sub(lambda m: mask_phone(m.group(0)), text)
    text = _BANK_RE.sub(lambda m: mask_bank(m.group(0)), text)
    text = _EMAIL_RE.sub(lambda m: mask_email(m.group(0)), text)
    return text


# ================= 数据分级（SPEC 1.5） =================


def assert_not_secret_to_public(level: str, destination: str) -> None:
    """铁律⑥：禁止客户涉密原始数据公域外流

    在调用第三方/公域接口前调用；level 为 DataLevel 值。
    """
    from backend.app.core.utils import DomainError

    if level == "secret" and destination in ("public_llm", "public_api"):
        raise DomainError(
            "涉密数据禁止流向公域接口（SPEC 铁律⑥：禁止客户原始涉密数据公域外流）",
            code="SECRET_DATA_EXFIL_BLOCKED",
        )


def ensure_case_llm_allowed(case_level: Any) -> None:
    """案件级公域模型门禁：SECRET 一律显式拒绝，不静默降级到公域。

    当前底层 Agent 尚未按案件 level 动态下发 secret 敏感度，因此即使配置了私有模型开关，
    也不能仅凭开关放行 SECRET；R2-10 完成端到端私有路由验证前统一拒绝。
    """
    from backend.app.core.utils import DomainError

    value = getattr(case_level, "value", case_level)
    value = str(value or "secret").lower()
    if value == "secret":
        raise DomainError(
            "涉密案件（SECRET）禁止调用公域模型；私有模型端到端路由未验证前保持显式拒绝，请转线下人工处理",
            code="SECRET_MODEL_UNAVAILABLE",
        )


def classify_text(text: str) -> str:
    """简单敏感探测：命中模式判定涉密，交由 GovernanceAgent 复核（阶段二）"""
    if _ID_CARD_RE.search(text or "") or _BANK_RE.search(text or ""):
        return "secret"
    if _PHONE_RE.search(text or "") or _EMAIL_RE.search(text or ""):
        return "internal"
    return "public"


def sanitize_for_log(payload: Any) -> Any:
    """结构化日志/审计 detail 脱敏（递归）"""
    if isinstance(payload, dict):
        return {k: (desensitize(v) if isinstance(v, str) else sanitize_for_log(v)) for k, v in payload.items()}
    if isinstance(payload, (list, tuple)):
        return [sanitize_for_log(v) for v in payload]
    if isinstance(payload, str):
        return desensitize(payload)
    return payload
