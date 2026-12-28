"""认证端点：注册/登录/刷新/登出"""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.app.api.v1.deps import get_current_user
from backend.app.audit.service import write_audit
from backend.app.core.config import get_settings
from backend.app.core.utils import AuthError, DomainError
from backend.app.crypto.service import decrypt_field, encrypt_field, mask_name
from backend.app.db.session import get_db
from backend.app.models import Role, User, UserRole
from backend.app.rbac.permissions import RoleEnum
from backend.app.schemas import (
    LoginRequest,
    LogoutRequest,
    MfaCodeRequest,
    RefreshRequest,
    RegisterRequest,
    TokenResponse,
)
from backend.app.security.jwt_service import (
    create_token_pair,
    decode_token,
    is_refresh_rotated,
    is_revoked,
    load_user_roles,
    mark_refresh_rotated,
    revoke_session,
    revoke_token,
)
from backend.app.security.login_service import (
    check_lock,
    hash_password,
    record_login_fail,
    record_login_success,
    verify_password,
)
from backend.app.security.mfa_service import (
    build_otpauth_uri,
    consume_recovery_code,
    generate_recovery_codes,
    generate_secret,
    hash_recovery_codes,
    verify_totp,
)
from backend.app.security.request_guard import issue_csrf_token
from backend.app.tenant.context import get_current_tenant_id, tenant_context

router = APIRouter(prefix="/auth", tags=["认证"])

# 注册允许的角色（管理员手动配其他角色）
SELF_REGISTER_ROLES = {RoleEnum.CLIENT.value, RoleEnum.PARALEGAL.value}
# 律师自注册：必须提供执业证号（SPEC 合规：执业证号加密存储，先注册后由管理员复核）
LAWYER_SELF_REGISTER = {RoleEnum.LAWYER.value}

# 律师执业证号：17 位数字（司法部统一编码），放宽到 6-30 位数字/字母/连字符兼容历史证号
_LICENSE_NO_RE = re.compile(r"^[0-9A-Za-z\-]{6,30}$")

ACCESS_COOKIE = "zjl_access_token"
REFRESH_COOKIE = "zjl_refresh_token"
CSRF_COOKIE = "zjl_csrf"


def _set_auth_cookies(response: Response, access: str, refresh: str, csrf: str) -> None:
    """浏览器会话 Cookie：access/refresh 为 httpOnly；CSRF 为同源可读双提交令牌。"""
    settings = get_settings()
    secure = settings.is_production
    response.set_cookie(
        ACCESS_COOKIE,
        access,
        max_age=settings.jwt_access_expire_minutes * 60,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
    )
    response.set_cookie(
        REFRESH_COOKIE,
        refresh,
        max_age=settings.jwt_refresh_expire_days * 86400,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/api/v1/auth",
    )
    response.set_cookie(
        CSRF_COOKIE,
        csrf,
        max_age=settings.jwt_refresh_expire_days * 86400,
        httponly=False,
        secure=secure,
        samesite="lax",
        path="/",
    )


def _clear_auth_cookies(response: Response) -> None:
    response.delete_cookie(ACCESS_COOKIE, path="/")
    response.delete_cookie(REFRESH_COOKIE, path="/api/v1/auth")
    response.delete_cookie(CSRF_COOKIE, path="/")


@router.post("/register", response_model=TokenResponse, summary="用户注册")
def register(body: RegisterRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    from backend.app.tenant.service import get_tenant_cached

    reg_tid = get_current_tenant_id()
    tenant_snap = get_tenant_cached(db, reg_tid)
    if tenant_snap is not None and tenant_snap.status != "active":
        raise DomainError("租户已停用，禁止注册新用户", code="TENANT_SUSPENDED")
    if tenant_snap is not None and tenant_snap.max_users > 0:
        from sqlalchemy import func

        n_users = db.execute(select(func.count(User.id)).where(User.tenant_id == reg_tid)).scalar() or 0
        if n_users >= tenant_snap.max_users:
            raise DomainError("租户用户数配额已满", code="TENANT_QUOTA_EXCEEDED")

    username = body.username or body.email  # 律师注册只填邮箱时，用户名默认取邮箱
    # 用户名/邮箱全局唯一（跨租户查重）
    if db.execute(select(User).where(User.username == username).execution_options(skip_tenant_filter=True)).first():
        raise DomainError("用户名已存在", code="USERNAME_TAKEN")
    if db.execute(select(User).where(User.email == body.email).execution_options(skip_tenant_filter=True)).first():
        raise DomainError("邮箱已注册", code="EMAIL_TAKEN")

    codes = [c for c in body.role_codes if c in SELF_REGISTER_ROLES] or [RoleEnum.CLIENT.value]
    license_no = (body.license_no or "").strip()
    want_lawyer = any(c in LAWYER_SELF_REGISTER for c in body.role_codes)
    if want_lawyer:
        if not license_no:
            raise DomainError("律师注册必须填写执业证号", code="LICENSE_NO_REQUIRED")
        if not _LICENSE_NO_RE.match(license_no):
            raise DomainError("执业证号格式不正确（6-30 位数字/字母/连字符）", code="LICENSE_NO_INVALID")
        codes = [RoleEnum.LAWYER.value]

    user = User(
        username=username,
        email=body.email,
        password_hash=hash_password(body.password),
        real_name_encrypted=encrypt_field(username),  # 实名信息由后台补录
        license_no_encrypted=encrypt_field(license_no) if license_no else None,
        review_status="pending" if want_lawyer else None,  # 律师自注册待主任复核
        tenant_id=reg_tid,
    )
    db.add(user)
    db.flush()
    for code in codes:
        role = db.execute(select(Role).where(Role.code == code)).scalar_one_or_none()
        if role:
            db.add(UserRole(user_id=user.id, role_id=role.id))
    db.commit()
    db.refresh(user)

    roles = load_user_roles(db, user.id)
    access, refresh = create_token_pair(user, roles)
    csrf = issue_csrf_token(user.id)
    _set_auth_cookies(response, access, refresh, csrf)
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        actor_role=roles[0] if roles else None,
        action="USER_REGISTER",
        resource_type="user",
        resource_id=user.id,
        ip=request.client.host if request.client else None,
        detail={"username": username, "roles": roles, "lawyer_self_registered": want_lawyer},
    )
    return TokenResponse(access_token=access, refresh_token=refresh, csrf_token=csrf)


@router.post("/login", response_model=TokenResponse, summary="登录（含失败锁定）")
def login(body: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    check_lock(body.username)  # 已锁定直接拒绝，且不泄露用户是否存在
    # 支持用户名或邮箱登录（律师注册默认用邮箱作为用户名）
    user = db.execute(
        select(User)
        .where(or_(User.username == body.username, User.email == body.username))
        .execution_options(skip_tenant_filter=True)
    ).scalar_one_or_none()

    ok = False
    if user and user.is_active:
        ok = verify_password(body.password, user.password_hash)
    else:
        verify_password(body.password, "$2b$12$" + "x" * 53)  # 恒定耗时防撞库侧信道

    if not ok:
        fails = record_login_fail(body.username)
        write_audit(
            db,
            trace_id=request.state.trace_id,
            actor_id=str(user.id) if user else None,
            action="LOGIN_FAIL",
            resource_type="user",
            ip=request.client.host if request.client else None,
            result="denied",
            detail={"username": body.username, "fails": fails},
        )
        raise AuthError("用户名或密码错误")

    # ---- MFA 二次验证（V3.0 R2-04）：开启后密码正确仍需 TOTP 或一次性恢复码 ----
    used_recovery = False
    if user.mfa_enabled:
        mfa_code = (body.mfa_code or "").strip()
        if not mfa_code:
            write_audit(
                db,
                trace_id=request.state.trace_id,
                actor_id=user.id,
                action="LOGIN_MFA_REQUIRED",
                resource_type="user",
                resource_id=user.id,
                ip=request.client.host if request.client else None,
                result="denied",
                detail={"username": body.username},
            )
            db.commit()
            raise AuthError("需要输入身份验证器动态码", code="MFA_REQUIRED")
        secret = decrypt_field(user.mfa_secret_encrypted or "")
        ok_mfa = verify_totp(secret, mfa_code)
        if not ok_mfa:
            remaining = consume_recovery_code(user.mfa_recovery_hashes, mfa_code)
            if remaining is not None:
                user.mfa_recovery_hashes = remaining
                ok_mfa = True
                used_recovery = True
        if not ok_mfa:
            write_audit(
                db,
                trace_id=request.state.trace_id,
                actor_id=user.id,
                action="LOGIN_MFA_FAILED",
                resource_type="user",
                resource_id=user.id,
                ip=request.client.host if request.client else None,
                result="denied",
                detail={"username": body.username},
            )
            db.commit()
            raise AuthError("动态验证码错误或已失效", code="MFA_INVALID")

    roles = load_user_roles(db, user.id)
    from backend.app.tenant.service import get_tenant_cached

    user_tid = user.tenant_id or "default"
    tenant_snap = get_tenant_cached(db, user_tid)
    if tenant_snap is not None and tenant_snap.status != "active" and "super_admin" not in roles:
        write_audit(
            db,
            trace_id=request.state.trace_id,
            actor_id=user.id,
            action="LOGIN_TENANT_SUSPENDED",
            resource_type="tenant",
            resource_id=user_tid,
            result="denied",
        )
        db.commit()
        raise DomainError("租户已停用，请联系平台管理员", code="TENANT_SUSPENDED")

    record_login_success(body.username)
    user.last_login_at = None
    from backend.app.core.utils import utcnow

    user.last_login_at = utcnow()
    with tenant_context(user_tid):
        db.commit()
        access, refresh = create_token_pair(user, roles)
        csrf = issue_csrf_token(user.id)
        _set_auth_cookies(response, access, refresh, csrf)
        write_audit(
            db,
            trace_id=request.state.trace_id,
            actor_id=user.id,
            actor_role=roles[0] if roles else None,
            action="LOGIN_SUCCESS",
            resource_type="user",
            resource_id=user.id,
            ip=request.client.host if request.client else None,
            detail={"mfa": bool(user.mfa_enabled), "recovery_code_used": used_recovery, "tenant_id": user_tid},
        )
        db.commit()
    return TokenResponse(access_token=access, refresh_token=refresh, csrf_token=csrf)


@router.post("/mfa/setup", summary="初始化 TOTP MFA（返回密钥与 otpauth URI）")
def mfa_setup(request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if user.mfa_enabled:
        raise DomainError("MFA 已启用，如需重置请先关闭", code="MFA_ALREADY_ENABLED")
    secret = generate_secret()
    user.mfa_secret_encrypted = encrypt_field(secret)
    user.mfa_recovery_hashes = None
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="MFA_SETUP_STARTED",
        resource_type="user",
        resource_id=user.id,
        ip=request.client.host if request.client else None,
        detail={"username": user.username},
    )
    db.commit()
    return {
        "secret": secret,
        "otpauth_uri": build_otpauth_uri(secret, user.username),
        "message": "请用身份验证器扫描/录入密钥，然后调用 /auth/mfa/enable 提交 6 位动态码完成启用",
    }


@router.post("/mfa/enable", summary="验证动态码并启用 MFA（返回一次性恢复码）")
def mfa_enable(
    body: MfaCodeRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if user.mfa_enabled:
        raise DomainError("MFA 已启用", code="MFA_ALREADY_ENABLED")
    secret = decrypt_field(user.mfa_secret_encrypted or "")
    if not secret:
        raise DomainError("请先调用 /auth/mfa/setup 初始化 MFA", code="MFA_NOT_INITIALIZED")
    if not verify_totp(secret, body.code):
        write_audit(
            db,
            trace_id=request.state.trace_id,
            actor_id=user.id,
            action="MFA_ENABLE_FAILED",
            resource_type="user",
            resource_id=user.id,
            result="denied",
            detail={"username": user.username},
        )
        db.commit()
        raise DomainError("动态验证码错误或已失效", code="MFA_INVALID")
    recovery_codes = generate_recovery_codes()
    user.mfa_enabled = True
    user.mfa_recovery_hashes = hash_recovery_codes(recovery_codes)
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="MFA_ENABLED",
        resource_type="user",
        resource_id=user.id,
        ip=request.client.host if request.client else None,
        detail={"username": user.username, "recovery_code_count": len(recovery_codes)},
    )
    db.commit()
    return {"enabled": True, "recovery_codes": recovery_codes, "message": "MFA 已启用，请妥善保存一次性恢复码"}


@router.post("/mfa/disable", summary="关闭 MFA（需动态码或恢复码，写审计）")
def mfa_disable(
    body: MfaCodeRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not user.mfa_enabled:
        raise DomainError("MFA 未启用", code="MFA_NOT_ENABLED")
    secret = decrypt_field(user.mfa_secret_encrypted or "")
    ok = verify_totp(secret, body.code)
    method = "totp"
    if not ok:
        remaining = consume_recovery_code(user.mfa_recovery_hashes, body.code)
        if remaining is not None:
            user.mfa_recovery_hashes = remaining
            ok = True
            method = "recovery_code"
    if not ok:
        write_audit(
            db,
            trace_id=request.state.trace_id,
            actor_id=user.id,
            action="MFA_DISABLE_FAILED",
            resource_type="user",
            resource_id=user.id,
            result="denied",
            detail={"username": user.username},
        )
        db.commit()
        raise DomainError("动态验证码错误或已失效", code="MFA_INVALID")
    user.mfa_enabled = False
    user.mfa_secret_encrypted = None
    user.mfa_recovery_hashes = None
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="MFA_DISABLED",
        resource_type="user",
        resource_id=user.id,
        ip=request.client.host if request.client else None,
        detail={"username": user.username, "method": method},
    )
    db.commit()
    return {"enabled": False, "message": "MFA 已关闭"}


@router.post("/refresh", response_model=TokenResponse, summary="刷新令牌")
def refresh(request: Request, response: Response, body: RefreshRequest | None = None, db: Session = Depends(get_db)):
    refresh_token = (body.refresh_token if body else None) or request.cookies.get(REFRESH_COOKIE)
    if not refresh_token:
        raise AuthError("缺少刷新令牌", code="TOKEN_INVALID")
    payload = decode_token(refresh_token, expected_type="refresh", check_revoked=False)
    jti = payload["jti"]
    sid = payload.get("sid")
    # 复用检测：已轮换过的 refresh 再次出现 → 判定泄露，吊销整个会话族（SPEC SEC-02）
    if is_refresh_rotated(jti):
        revoke_session(sid)
        write_audit(
            db,
            trace_id=request.state.trace_id,
            actor_id=payload.get("sub"),
            action="REFRESH_REUSE_DETECTED",
            resource_type="user",
            resource_id=payload.get("sub"),
            result="denied",
            detail={"sid": sid},
        )
        raise AuthError("检测到令牌复用，会话已失效，请重新登录")
    if is_revoked(jti):
        raise DomainError("令牌已被吊销", code="TOKEN_REVOKED")
    user = db.get(User, payload["sub"], execution_options={"skip_tenant_filter": True})
    if not user or not user.is_active:
        raise AuthError("用户不可用")
    from backend.app.tenant.service import get_tenant_cached

    user_tid = user.tenant_id or "default"
    roles = load_user_roles(db, user.id)
    tenant_snap = get_tenant_cached(db, user_tid)
    if tenant_snap is not None and tenant_snap.status != "active" and "super_admin" not in roles:
        raise DomainError("租户已停用，请联系平台管理员", code="TENANT_SUSPENDED")
    with tenant_context(user_tid):
        access, new_refresh = create_token_pair(user, roles, sid=sid)
    # 轮换：旧 refresh 立即吊销并标记已使用
    import time as _time

    remaining = max(1, int(payload.get("exp", _time.time() + 60) - _time.time()))
    revoke_token(jti, expires_in=remaining)
    mark_refresh_rotated(jti, ttl=remaining)
    csrf = issue_csrf_token(user.id)
    _set_auth_cookies(response, access, new_refresh, csrf)
    return TokenResponse(access_token=access, refresh_token=new_refresh, csrf_token=csrf)


@router.post("/logout", summary="登出（令牌吊销）")
def logout(
    request: Request,
    response: Response,
    body: LogoutRequest | None = None,
    db: Session = Depends(get_db),
):
    """登出时吊销 refresh token（防重放：注销后旧令牌立即可废）并清理 Cookie"""
    refresh_token = (body.refresh_token if body else None) or request.cookies.get(REFRESH_COOKIE)
    try:
        if refresh_token:
            payload = decode_token(refresh_token, expected_type="refresh", check_revoked=False)
            revoke_token(payload["jti"])
            revoke_session(payload.get("sid"))
            write_audit(
                db,
                trace_id=request.state.trace_id,
                actor_id=payload["sub"],
                action="LOGOUT",
                resource_type="user",
                resource_id=payload["sub"],
            )
            db.commit()
    except DomainError:
        # 无效令牌登出不报错（幂等）
        pass
    _clear_auth_cookies(response)
    return {"message": "已登出"}


@router.get("/me", summary="当前用户信息（脱敏）")
def me(request: Request, db: Session = Depends(get_db)):
    from backend.app.api.v1.deps import get_current_user
    from backend.app.crypto.service import decrypt_field

    user = get_current_user(request, db)
    roles = load_user_roles(db, user.id)
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "real_name_masked": mask_name(decrypt_field(user.real_name_encrypted) or ""),
        "roles": roles,
        "is_active": user.is_active,
        "review_status": user.review_status,
        "mfa_enabled": user.mfa_enabled,
    }
