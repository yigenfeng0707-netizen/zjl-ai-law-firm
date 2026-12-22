"""
登录安全（SPEC 1.4.1/1.5）

- 登录失败计数 + 锁定（Redis，N 次失败锁 M 分钟）
- 密码哈希：passlib bcrypt
- 撞库防护：恒定时间校验、锁定用户不泄露具体原因
"""

from __future__ import annotations

from passlib.context import CryptContext

from backend.app.core.config import get_settings
from backend.app.core.utils import AuthError
from backend.app.security.redis_client import get_redis

_pwd_ctx = CryptContext(schemes=["bcrypt"], deprecated="auto")

_FAIL_PREFIX = "login:fail:"
_LOCK_PREFIX = "login:lock:"


def hash_password(plain: str) -> str:
    return _pwd_ctx.hash(plain)


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return _pwd_ctx.verify(plain, hashed)
    except Exception:
        return False


def check_lock(username: str) -> None:
    """登录前置检查：已锁定直接拒绝（不泄露是否有此用户）"""
    r = get_redis()
    if r.exists(f"{_LOCK_PREFIX}{username}"):
        raise AuthError("账号已锁定，请稍后再试")


def record_login_fail(username: str) -> int:
    """记录失败次数；达到阈值锁定。返回当前失败次数"""
    settings = get_settings()
    r = get_redis()
    key = f"{_FAIL_PREFIX}{username}"
    fails = r.incr(key)
    r.expire(key, settings.login_lock_minutes * 60 * 4)  # 计数窗口
    if fails >= settings.login_max_fail:
        r.set(f"{_LOCK_PREFIX}{username}", "1", ex=settings.login_lock_minutes * 60)
        r.delete(key)
    return fails


def record_login_success(username: str) -> None:
    r = get_redis()
    r.delete(f"{_FAIL_PREFIX}{username}")


def remaining_attempts(username: str) -> int:
    settings = get_settings()
    r = get_redis()
    fails = int(r.get(f"{_FAIL_PREFIX}{username}") or 0)
    return max(settings.login_max_fail - fails, 0)
