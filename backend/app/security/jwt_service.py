"""
JWT 签发/校验/吊销（SPEC 1.4.1 + 1.5）

- access + refresh 双令牌
- 吊销：Redis 白名单/黑名单（登出、管理员强制下线）
- 防重放：token_id (jti) 唯一，吊销后不可复用
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from jwt import InvalidTokenError
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.core.config import get_settings
from backend.app.core.utils import DomainError
from backend.app.models import Role, User, UserRole
from backend.app.security.principal import Principal
from backend.app.security.redis_client import get_redis

ACCESS_TYPE = "access"
REFRESH_TYPE = "refresh"

_RV_PREFIX = "jwt:revoked:"  # 吊销集合按 jti
_ROTATED_PREFIX = "jwt:rotated:"  # 已轮换（已使用）的 refresh jti，用于复用检测
_SID_REVOKED_PREFIX = "jwt:sid_revoked:"  # 会话族吊销（复用检测时吊销整族）
_RV_TTL_MARGIN = 60


def _jwt_algorithm() -> str:
    alg = get_settings().jwt_algorithm
    if alg not in {"HS256", "HS384", "HS512"}:
        raise DomainError("JWT 算法不在允许白名单内", code="JWT_ALGORITHM_FORBIDDEN")
    return alg


def _encode(payload: dict[str, Any]) -> str:
    settings = get_settings()
    return jwt.encode(payload, settings.secret_key, algorithm=_jwt_algorithm())


def create_token_pair(user: User, role_codes: list[str], sid: str | None = None) -> tuple[str, str]:
    """签发 access + refresh；sid 为会话族 ID（refresh 轮换时沿用，复用检测可吊销整族）"""
    settings = get_settings()
    now = datetime.now(UTC)
    session_id = sid or str(uuid.uuid4())
    access_jti = str(uuid.uuid4())
    access_exp = now + timedelta(minutes=settings.jwt_access_expire_minutes)
    refresh_jti = str(uuid.uuid4())
    refresh_exp = now + timedelta(days=settings.jwt_refresh_expire_days)

    access = _encode(
        {
            "sub": user.id,
            "username": user.username,
            "roles": role_codes,
            "tid": getattr(user, "tenant_id", None) or "default",
            "type": ACCESS_TYPE,
            "jti": access_jti,
            "sid": session_id,
            "iat": now,
            "exp": access_exp,
        }
    )
    refresh = _encode(
        {
            "sub": user.id,
            "type": REFRESH_TYPE,
            "jti": refresh_jti,
            "sid": session_id,
            "iat": now,
            "exp": refresh_exp,
        }
    )
    return access, refresh


def decode_token(token: str, expected_type: str = ACCESS_TYPE, check_revoked: bool = True) -> dict[str, Any]:
    settings = get_settings()
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=[_jwt_algorithm()])
    except InvalidTokenError as e:
        raise DomainError("令牌无效或已过期", code="TOKEN_INVALID") from e
    if payload.get("type") != expected_type:
        raise DomainError("令牌类型错误", code="TOKEN_TYPE_MISMATCH")
    jti = payload.get("jti")
    if not jti:
        raise DomainError("令牌缺少 jti", code="TOKEN_INVALID")
    if check_revoked:
        sid = payload.get("sid")
        if sid and is_session_revoked(sid):
            raise DomainError("会话已失效（检测到令牌复用）", code="TOKEN_REUSE_DETECTED")
        if is_revoked(jti):
            raise DomainError("令牌已被吊销", code="TOKEN_REVOKED")
    return payload


def revoke_token(jti: str, expires_in: int | None = None) -> None:
    """吊销令牌（登出 / 强制下线）；TTL 跟随令牌自然过期，到期自动清理"""
    r = get_redis()
    ttl = expires_in if expires_in else get_settings().jwt_refresh_expire_days * 86400 + _RV_TTL_MARGIN
    r.set(f"{_RV_PREFIX}{jti}", "1", ex=max(ttl, 1))


def is_revoked(jti: str) -> bool:
    r = get_redis()
    return bool(r.exists(f"{_RV_PREFIX}{jti}"))


def mark_refresh_rotated(jti: str, ttl: int | None = None) -> None:
    """标记 refresh jti 已被轮换使用；再次出现即判定为令牌复用"""
    r = get_redis()
    t = ttl if ttl else get_settings().jwt_refresh_expire_days * 86400 + _RV_TTL_MARGIN
    r.set(f"{_ROTATED_PREFIX}{jti}", "1", ex=max(t, 1))


def is_refresh_rotated(jti: str) -> bool:
    return bool(get_redis().exists(f"{_ROTATED_PREFIX}{jti}"))


def revoke_session(sid: str | None) -> None:
    """吊销整个会话族（复用检测/强制下线）"""
    if not sid:
        return
    r = get_redis()
    r.set(f"{_SID_REVOKED_PREFIX}{sid}", "1", ex=get_settings().jwt_refresh_expire_days * 86400 + _RV_TTL_MARGIN)


def is_session_revoked(sid: str) -> bool:
    return bool(get_redis().exists(f"{_SID_REVOKED_PREFIX}{sid}"))


def principal_from_payload(payload: dict[str, Any]) -> Principal:
    return Principal(
        user_id=payload["sub"],
        username=payload.get("username", ""),
        roles=payload.get("roles", []),
        token_id=payload.get("jti", ""),
        sid=payload.get("sid", ""),
        tenant_id=payload.get("tid") or "default",
    )


def load_user_roles(db: Session, user_id: str) -> list[str]:
    rows = db.execute(
        select(Role.code).join(UserRole, UserRole.role_id == Role.id).where(UserRole.user_id == user_id)
    ).all()
    return [r[0] for r in rows]
