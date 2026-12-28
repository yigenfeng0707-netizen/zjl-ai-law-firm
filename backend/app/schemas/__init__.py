"""Pydantic DTO（请求/响应模型）"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, EmailStr, Field


class RegisterRequest(BaseModel):
    username: str | None = Field(None, min_length=3, max_length=64, description="不传则默认用邮箱作为用户名")
    password: str = Field(min_length=8, max_length=128)
    email: EmailStr
    role_codes: list[str] = Field(
        default_factory=list, description="角色编码列表（自注册仅允许 client/paralegal/lawyer）"
    )
    license_no: str | None = Field(
        None, min_length=6, max_length=30, description="律师执业证号；传了才允许自注册律师角色"
    )


class LoginRequest(BaseModel):
    username: str
    password: str
    mfa_code: str | None = Field(None, max_length=32, description="已开启 MFA 时必填：TOTP 动态码或一次性恢复码")


class MfaCodeRequest(BaseModel):
    code: str = Field(min_length=6, max_length=32, description="TOTP 动态码或恢复码")


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "Bearer"  # noqa: S105 OAuth2 固定字段值
    csrf_token: str = Field("", description="敏感操作回传 X-CSRF-Token")


class RefreshRequest(BaseModel):
    refresh_token: str | None = Field(None, description="浏览器 Cookie 会话可省略，服务端从 httpOnly Cookie 读取")


class LogoutRequest(BaseModel):
    refresh_token: str | None = Field(None, description="浏览器 Cookie 会话可省略，服务端从 httpOnly Cookie 读取")


# ================= 客户/案件 =================


class ClientCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255, description="客户名称")
    is_enterprise: bool = False
    org_name: str | None = None
    id_card: str | None = Field(None, description="身份证号（涉密，AES 加密入库）")
    contact: str | None = Field(None, description="联系方式（涉密加密）")


class ClientView(BaseModel):
    id: str
    name_masked: str
    is_enterprise: bool
    org_name: str | None = None

    model_config = {"from_attributes": False}


class CaseCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    client_id: str
    description: str | None = None
    risk_level: str = Field("medium", description="low/medium/high/critical")
    level: str = Field(
        "secret", pattern="^(public|internal|secret)$", description="数据密级 public/internal/secret，默认涉密"
    )
    force_manual: bool = Field(False, description="强制人工业务（刑事/重大并购/出庭等）")


class CaseAssignRequest(BaseModel):
    user_id: str
    role_in_case: str = Field("承办律师")
    can_read: bool = True
    can_write: bool = False
    can_approve: bool = Field(False, description="律师终审权（仅持证律师可授予）")


class CaseView(BaseModel):
    id: str
    case_no: str
    title: str
    status: str
    risk_level: str
    force_manual: bool
    level: str = "secret"
    description: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class AuditView(BaseModel):
    id: int
    trace_id: str
    actor_id: str | None = None
    action: str
    result: str
    created_at: datetime
    detail: str | None = None

    model_config = {"from_attributes": True}


class ApiError(BaseModel):
    code: str
    message: str
    trace_id: str | None = None
