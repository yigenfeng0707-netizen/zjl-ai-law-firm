"""当前会话主体：携带用户标识与角色，供权限/审计层使用"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Principal:
    user_id: str
    username: str
    roles: list[str] = field(default_factory=list)
    token_id: str = ""
    sid: str = ""  # JWT id（吊销依据）
    tenant_id: str = "default"
    ip: str | None = None
    user_agent: str | None = None

    @property
    def is_authenticated(self) -> bool:
        return bool(self.user_id)

    def has_role(self, code: str) -> bool:
        return code in self.roles
