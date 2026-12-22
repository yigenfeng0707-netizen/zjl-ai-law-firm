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

from jose import JWTError, jwt
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.core.config import get_settings
from backend.app.core.utils import DomainError
from backend.app.models import Role, User, UserRole
from backend.app.security.principal import Principal
from backend.app.security.redis_client import get_redis

ACCESS_TYPE = "access"
REFRESH_TYPE = "refresh"

_RV_PREFIX = "jwt:revoked:"   # 吊销集合按 jti
_RV_TTL_MARGIN = 60


def _encode(payload: dict[str, Any]) -> str:
    settings = get_settings()
    return jwt.encode(payload, settings.secret_key, algorithm=settings.jwt_algorithm)


def create_token_pair(user: User, role_codes: list[str]) -> tuple[str, str]:
    """签发 access + refresh"""
    settings = get_settings()
    now = datetime.now(UTC)
    access_jti = str(uuid.uuid4())
    access_exp = now + timedelta(minutes=settings.jwt_access_expire_minutes)
    refresh_jti = str(uuid.uuid4())
    refresh_exp = now + timedelta(days=settings.jwt_refresh_expire_days)

    access = _encode(
        {
            "sub": user.id,
            "username": user.username,
            "roles": role_codes,
            "type": ACCESS_TYPE,
            "jti": access_jti,
            "iat": now,
            "exp": access_exp,
        }
    )
    refresh = _encode(
        {
            "sub": user.id,
            "type": REFRESH_TYPE,
            "jti": refresh_jti,
            "iat": now,
            "exp": refresh_exp,
        }
    )
    return access, refresh


def decode_token(token: str, expected_type: str = ACCESS_TYPE) -> dict[str, Any]:
    settings = get_settings()
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=[settings.jwt_algorithm])
    except JWTError as e:
        raise DomainError("令牌无效或已过期", code="TOKEN_INVALID") from e
    if payload.get("type") != expected_type:
        raise DomainError("令牌类型错误", code="TOKEN_TYPE_MISMATCH")
    jti = payload.get("jti")
    if not jti:
        raise DomainError("令牌缺少 jti", code="TOKEN_INVALID")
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


def principal_from_payload(payload: dict[str, Any]) -> Principal:
    return Principal(
        user_id=payload["sub"],
        username=payload.get("username", ""),
        roles=payload.get("roles", []),
        token_id=payload.get("jti", ""),
    )


def load_user_roles(db: Session, user_id: str) -> list[str]:
    rows = db.execute(
        select(Role.code).join(UserRole, UserRole.role_id == Role.id).where(UserRole.user_id == user_id)
    ).all()
    return [r[0] for r in rows]
