"""AI 律师助理（数字员工）角色层（V3.0 D1）

数字员工只做“角色封装 + 白名单 + 边界 + 审计”，复用现有 Agent 能力；
不新增模型、不允许终审/交付/签章/知识发布等终态动作。
"""

from backend.app.digital_staff.registry import ROLES, DigitalStaffRole, get_role

__all__ = ["ROLES", "DigitalStaffRole", "get_role"]
