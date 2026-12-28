"""认证依赖：从请求状态提取已认证 Principal"""

from __future__ import annotations

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from backend.app.core.utils import AuthError, PermissionDeniedError
from backend.app.db.session import get_db
from backend.app.models import User
from backend.app.rbac.service import require_permission
from backend.app.security.principal import Principal


def get_current_principal(request: Request) -> Principal:
    principal: Principal | None = getattr(request.state, "principal", None)
    if not principal or not principal.is_authenticated:
        raise AuthError("未认证或令牌已失效")
    return principal


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    principal = get_current_principal(request)
    # 超管跨租户 impersonate 时仍能加载本人账号；租户隔离由下方一致性断言与查询钩子保障
    user = db.get(User, principal.user_id, execution_options={"skip_tenant_filter": True})
    if user is None or not user.is_active:
        raise AuthError("用户不存在或已停用")
    acting_tid = getattr(request.state, "tenant_id", None) or user.tenant_id
    if not getattr(request.state, "tenant_impersonated", False) and user.tenant_id != acting_tid:
        raise AuthError("会话租户与账号归属不一致", code="TOKEN_INVALID")
    return user


def require_perms(*codes: str):
    """端点级权限守卫：require_perms('case:write')"""

    def dependency(request: Request, db: Session = Depends(get_db)) -> User:
        user = get_current_user(request, db)
        for code in codes:
            require_permission(db, user, code)
        return user

    return dependency


def ensure_lawyer_approved(user: User) -> None:
    """律师注册复核门禁：待复核/被驳回的律师不能接案（发起编排）与终审。

    仅拦截显式 pending/rejected；None（非律师或历史账号）与 approved 均放行。
    """
    if user.review_status in ("pending", "rejected"):
        reason = "待主任复核" if user.review_status == "pending" else "复核未通过"
        raise PermissionDeniedError(f"账号{reason}，复核通过前无法接案")


def optional_case_member(*, write: bool = False, approve: bool = False):
    """行级权限守卫工厂：resource_id 由路径参数提供（key 可配置）"""

    def dependency(request: Request, case_id: str, db: Session = Depends(get_db)) -> User:
        from backend.app.rbac.service import can_access_case, can_approve_case

        user = get_current_user(request, db)
        if not can_access_case(db, user, case_id, write=write):
            raise PermissionDeniedError("无权访问该案件（行级数据权限拦截）")
        if approve and not can_approve_case(db, user, case_id):
            raise PermissionDeniedError("仅承办执业律师可终审该案件（SPEC 铁律⑤）")
        return user

    return dependency
