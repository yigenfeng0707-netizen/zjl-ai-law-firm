"""
RBAC 权限矩阵（SPEC 1.4.1：JWT + RBAC 细粒度权限；阶段一：9 大角色完整落地）

权限点命名：resource:action
  - case:read / case:write / case:approve（律师终审）
  - draft:read / draft:review / draft:deliver
  - audit:read / audit:export
  - user:manage / role:manage
  - finance:read / finance:write
  - qa:gate / qa:config
  - compliance:review / compliance:export
  - client:read / client:write

矩阵为生产级固定配置，变更需走合规审批（SPEC 1.4.2 版本化管控）。
"""

from __future__ import annotations

from backend.app.models import RoleEnum

# ================= 权限点清单 =================

PERMISSION_CODES: dict[str, str] = {
    "case:read": "查看案件",
    "case:write": "创建/编辑案件",
    "case:approve": "案件文书终审批（持证律师）",
    "case:assign": "案件成员分配",
    "draft:read": "查看文书草稿",
    "draft:review": "文书质检",
    "draft:deliver": "文书交付（终审后）",
    "client:read": "查看客户信息",
    "client:write": "创建/编辑客户",
    "audit:read": "查看审计日志",
    "audit:export": "导出审计日志（监管核查）",
    "finance:read": "查看账单/成本",
    "finance:write": "生成账单/成本核算",
    "qa:gate": "操作质量门禁",
    "qa:config": "配置质量门禁规则",
    "compliance:review": "合规审查",
    "compliance:export": "导出合规报告",
    "user:manage": "用户管理",
    "role:manage": "角色权限管理",
    "system:admin": "系统管理",
    # 阶段四：CRM / 支付 / 签章 / OCR
    "crm:read": "查看客户档案/工单/回访",
    "crm:write": "创建/编辑客户档案与工单",
    "crm:followup": "回访任务处理",
    "payment:read": "查看支付订单",
    "payment:write": "创建/关闭支付订单",
    "esign:seal": "电子签章/验签",
    "ocr:read": "OCR 文字识别",
    # 知识运营后台（T-16：编辑与复核分离，双人复核由 API 强校验）
    "kb:read": "查看知识库草稿/发布态与变更日志",
    "kb:write": "新增/修订知识草稿与批量导入",
    "kb:review": "复核知识变更（通过/驳回/失效）",
    "kb:publish": "发布知识版本、回滚模板与重建向量",
    # V3.0 数字员工（AI 律师助理；仅内部辅助，不授予终审/交付/签章权限）
    "digital_staff:use": "使用 AI 律师助理（数字员工）",
    # R3-04 客户门户（仅 client 角色；与内部案件成员权限隔离）
    "portal:access": "访问客户门户",
}

# ================= 9 大角色权限矩阵 =================

ROLE_PERMISSIONS: dict[RoleEnum, list[str]] = {
    RoleEnum.SUPER_ADMIN: list(PERMISSION_CODES),  # 平台超管（技术主体责任边界内）
    RoleEnum.ADMIN: [
        "user:manage",
        "role:manage",
        "system:admin",
        "case:read",
        "case:write",
        "case:assign",
        "client:read",
        "client:write",
        "audit:read",
        "compliance:review",
        "crm:read",
        "payment:read",
        "digital_staff:use",
        "ocr:read",
        "kb:read",
        "kb:write",
        "kb:review",
        "kb:publish",
    ],
    RoleEnum.MANAGING_PARTNER: [
        "case:read",
        "case:write",
        "case:assign",
        "case:approve",
        "client:read",
        "client:write",
        "audit:read",
        "compliance:review",
        "draft:read",
        "draft:review",
        "draft:deliver",
        "crm:read",
        "crm:write",
        "crm:followup",
        "payment:read",
        "esign:seal",
        "ocr:read",
        "kb:read",
        "kb:review",
        "kb:publish",
        "digital_staff:use",
    ],
    RoleEnum.LAWYER: [
        "case:read",
        "case:write",
        "case:approve",
        "draft:read",
        "draft:review",
        "draft:deliver",
        "client:read",
        "client:write",
        "crm:read",
        "crm:write",
        "crm:followup",
        "payment:read",
        "esign:seal",
        "ocr:read",
        "digital_staff:use",
    ],
    RoleEnum.PARALEGAL: [
        "case:read",
        "case:write",
        "draft:read",
        "client:read",
        "crm:read",
        "crm:write",
        "crm:followup",
        "ocr:read",
        "digital_staff:use",
    ],
    RoleEnum.FINANCE: [
        "finance:read",
        "finance:write",
        "case:read",
        "client:read",
        "audit:read",
        "payment:read",
        "payment:write",
    ],
    RoleEnum.QA: [
        "qa:gate",
        "qa:config",
        "case:read",
        "draft:read",
        "draft:review",
        "audit:read",
    ],
    RoleEnum.COMPLIANCE: [
        "compliance:review",
        "compliance:export",
        "audit:read",
        "audit:export",
        "case:read",
    ],
    RoleEnum.CLIENT: [
        "case:read",  # 仅限本人案件（行级权限强制约束）
        "draft:read",  # 仅限已交付文书
        "portal:access",  # R3-04 客户门户（按 ClientPortalAccount 绑定过滤，不复用内部成员关系）
    ],
}

ROLE_NAMES: dict[RoleEnum, str] = {
    RoleEnum.SUPER_ADMIN: "平台超级管理员",
    RoleEnum.ADMIN: "律所管理员",
    RoleEnum.MANAGING_PARTNER: "管理合伙人",
    RoleEnum.LAWYER: "执业律师",
    RoleEnum.PARALEGAL: "律师助理",
    RoleEnum.FINANCE: "财务",
    RoleEnum.QA: "质量门禁专员",
    RoleEnum.COMPLIANCE: "合规官",
    RoleEnum.CLIENT: "客户",
}

# 律师角色集合（SPEC 1.1：终审签字必须持证执业律师）
LAWYER_ROLES: frozenset[RoleEnum] = frozenset({RoleEnum.LAWYER, RoleEnum.MANAGING_PARTNER})
