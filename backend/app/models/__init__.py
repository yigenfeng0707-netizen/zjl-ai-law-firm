"""
ORM 模型层（SPEC 1.4.1 + 1.5 + 阶段一）

设计要点：
- RBAC 9 大角色 + 权限矩阵（rbac/roles.py 固化）
- 行级数据权限：case_members 表约束 谁能访问哪个案件（防越权核心）
- 涉密字段加密：SensitiveText 自定义类型，入库前 AES 加密（crypto 层实现）
- 审计日志哈希链：prev_hash = sha256(上一条记录)，不可篡改可验证
- 数据三级分级：DataLevel枚举（公开/内部/涉密）贯穿全表
"""

from __future__ import annotations

import enum
import json
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy import (
    Enum as SAEnum,
)
from sqlalchemy import types as sa_types
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.core.utils import gen_id, utcnow
from backend.app.db.session import Base
from backend.app.tenant.orm import TenantScoped


def pg_enum(enum_cls) -> SAEnum:
    """PG 枚举列按 .value 存取（对齐 alembic 迁移中的小写字面量），而非默认的成员名"""
    return SAEnum(enum_cls, values_callable=lambda e: [m.value for m in enum_cls])


class VectorOrText(sa_types.TypeDecorator):
    """方言自适应向量列：PG 用 pgvector.Vector(1024)，SQLite（单测）降级 Text（JSON 序列化）"""

    impl = sa_types.Text
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            from pgvector.sqlalchemy import Vector

            return dialect.type_descriptor(Vector(1024))
        return dialect.type_descriptor(sa_types.Text())

    def process_bind_param(self, value, dialect):
        if dialect.name == "postgresql":
            if isinstance(value, str):
                return json.loads(value)
            return value
        if isinstance(value, list):
            return json.dumps(value)
        return value

    def process_result_value(self, value, dialect):
        if dialect.name == "postgresql" and isinstance(value, str):
            try:
                return json.loads(value)
            except json.JSONDecodeError:
                return value
        return value


# ================= 枚举（SPEC 固定值，禁止自定义） =================


class RoleEnum(str, enum.Enum):
    """SPEC 1.4.1/阶段一：RBAC 9 大角色"""

    SUPER_ADMIN = "super_admin"  # 平台超级管理员（技术主体）
    ADMIN = "admin"  # 律所管理员
    MANAGING_PARTNER = "managing_partner"  # 主任/管理合伙人
    LAWYER = "lawyer"  # 执业律师（核心，终审签字人）
    PARALEGAL = "paralegal"  # 律师助理
    FINANCE = "finance"  # 财务
    QA = "qa"  # 质量门禁/QA
    COMPLIANCE = "compliance"  # 合规官
    CLIENT = "client"  # 客户


class DataLevel(str, enum.Enum):
    """SPEC 1.5：三级数据分级"""

    PUBLIC = "public"  # 公开数据
    INTERNAL = "internal"  # 内部数据
    SECRET = "secret"  # noqa: S105 数据分级枚举值（非口令），涉密敏感数据


class CaseStatus(str, enum.Enum):
    """案件状态机（对齐 16 Agent 流转）"""

    INTAKE = "intake"  # IntakeAgent 需求采集
    CONFLICT = "conflict"  # ConflictAgent 利益冲突检索
    TRIAGE = "triage"  # TriageAgent 分级分诊
    ANALYZING = "analyzing"  # Fact/Ontology/Research/Risk 分析中
    DRAFTING = "drafting"  # DraftAgent 文书草稿
    REVIEW = "review"  # RedTeam + QAGate 质量门禁
    LAWYER_REVIEW = "lawyer_review"  # 律师工作台人工终审
    DELIVERED = "delivered"  # DeliveryAgent 已交付
    ARCHIVED = "archived"  # 归档
    BLOCKED = "blocked"  # 熔断降级人工（SPEC 1.4.2 失败安全）


class CaseRiskLevel(str, enum.Enum):
    """案件风险等级（Triage/Risk Agent 输出）"""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"  # 强制人工業務，零自动化


# ================= 基类混入 =================


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=utcnow, nullable=False
    )


# ================= 租户主表（R4-01 SCALE-01） =================


class Tenant(TimestampMixin, Base):
    """租户主表（平台共享主数据；config_json 存租户级配置覆盖 JSON）"""

    __tablename__ = "tenants"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # slug，默认租户为 default
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False, index=True)  # active/suspended
    max_cases: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # 0 表示不限
    max_users: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # 0 表示不限
    config_json: Mapped[str | None] = mapped_column(Text, nullable=True)


# ================= RBAC 体系 =================


class User(TenantScoped, TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("usr_"))
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    email: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=False)
    phone_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)  # 涉密字段：AES 加密存储
    real_name_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)  # 真实姓名脱敏存储
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_locked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # 律师执业证号（仅律师角色）；加密存储
    license_no_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 律师注册复核状态（仅律师角色）：pending 待主任复核 / approved 已通过 / rejected 已驳回；非律师为 NULL
    review_status: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    # TOTP MFA（V3.0 R2-04 / SPEC SEC-01）：密钥与恢复码哈希均不落明文
    mfa_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    mfa_secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    mfa_recovery_hashes: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    roles: Mapped[list[Role]] = relationship("Role", secondary="user_roles", back_populates="users")
    case_memberships: Mapped[list[CaseMember]] = relationship("CaseMember", back_populates="user")

    __table_args__ = (CheckConstraint("length(username) >= 3", name="ck_users_username_len"),)


class Role(Base):
    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)  # RoleEnum 值
    name: Mapped[str] = mapped_column(String(64), nullable=False)  # 中文显示名
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_builtin: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)  # 内置角色禁止删除

    users: Mapped[list[User]] = relationship("User", secondary="user_roles", back_populates="roles")
    permissions: Mapped[list[Permission]] = relationship(
        "Permission", secondary="role_permissions", back_populates="roles"
    )


class Permission(Base):
    """权限点：resource:action（如 case:read / audit:export）"""

    __tablename__ = "permissions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)  # e.g. case:write
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)

    roles: Mapped[list[Role]] = relationship("Role", secondary="role_permissions", back_populates="permissions")


class UserRole(Base):
    """用户-角色关联"""

    __tablename__ = "user_roles"

    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    role_id: Mapped[int] = mapped_column(Integer, ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True)
    granted_by: Mapped[str | None] = mapped_column(String(64), nullable=True)  # 授权人（审计）
    granted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class RolePermission(Base):
    """角色-权限关联（SPEC 1.4.1：RBAC 细粒度权限矩阵）"""

    __tablename__ = "role_permissions"

    role_id: Mapped[int] = mapped_column(Integer, ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True)
    permission_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("permissions.id", ondelete="CASCADE"), primary_key=True
    )


# ================= 业务实体 =================


class Client(TenantScoped, TimestampMixin, Base):
    """客户（SPEC 1.1：客户承担提交材料真实性责任）"""

    __tablename__ = "clients"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("cli_"))
    name_encrypted: Mapped[str] = mapped_column(Text, nullable=False)  # 客户名称（涉密加密）
    id_card_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)  # 身份证（涉密加密）
    contact_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)  # 联系方式（涉密加密）
    org_name: Mapped[str | None] = mapped_column(String(255), nullable=True)  # 企业名称（内部级）
    is_enterprise: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    level: Mapped[DataLevel] = mapped_column(pg_enum(DataLevel), default=DataLevel.SECRET, nullable=False)

    cases: Mapped[list[Case]] = relationship("Case", back_populates="client")


class Case(TenantScoped, TimestampMixin, Base):
    """案件（核心实体，全状态机流转）"""

    __tablename__ = "cases"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("case_"))
    case_no: Mapped[str] = mapped_column(String(64), index=True, nullable=False)  # 案件编号（租户内唯一）
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    client_id: Mapped[str] = mapped_column(String(64), ForeignKey("clients.id", ondelete="RESTRICT"), nullable=False)
    status: Mapped[CaseStatus] = mapped_column(
        pg_enum(CaseStatus), default=CaseStatus.INTAKE, nullable=False, index=True
    )
    risk_level: Mapped[CaseRiskLevel] = mapped_column(
        pg_enum(CaseRiskLevel), default=CaseRiskLevel.MEDIUM, nullable=False
    )
    # 强制人工业务标记（SPEC 1.2.2：刑事/重大并购/出庭等零自动化）
    force_manual: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    level: Mapped[DataLevel] = mapped_column(pg_enum(DataLevel), default=DataLevel.SECRET, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    client: Mapped[Client] = relationship("Client", back_populates="cases")
    members: Mapped[list[CaseMember]] = relationship("CaseMember", back_populates="case", cascade="all, delete-orphan")
    documents: Mapped[list[CaseDocument]] = relationship(
        "CaseDocument", back_populates="case", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("ix_cases_status_risk", "status", "risk_level"),
        UniqueConstraint("tenant_id", "case_no", name="uq_cases_tenant_case_no"),
    )


class CaseMember(TenantScoped, TimestampMixin, Base):
    """案件成员 = 行级数据权限核心（SPEC 1.5：员工无法查看非授权客户涉密数据）"""

    __tablename__ = "case_members"

    case_id: Mapped[str] = mapped_column(String(64), ForeignKey("cases.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    role_in_case: Mapped[str] = mapped_column(String(32), nullable=False)  # 承办律师/协办/助理/质检
    can_read: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    can_write: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    can_approve: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)  # 律师终审权

    case: Mapped[Case] = relationship("Case", back_populates="members")
    user: Mapped[User] = relationship("User", back_populates="case_memberships")

    __table_args__ = (UniqueConstraint("case_id", "user_id", name="uq_case_member"),)


class CaseDocument(TenantScoped, TimestampMixin, Base):
    """案件文档（MinIO 对象引用 + 涉密元数据）"""

    __tablename__ = "case_documents"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("doc_"))
    case_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("cases.id", ondelete="CASCADE"), nullable=False, index=True
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    object_key: Mapped[str] = mapped_column(String(512), nullable=False)  # MinIO 对象键（不入库内容）
    content_type: Mapped[str] = mapped_column(String(128), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    level: Mapped[DataLevel] = mapped_column(pg_enum(DataLevel), default=DataLevel.SECRET, nullable=False)
    # 摘要（内部级，供检索）；原文涉密只存 MinIO 加密桶
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    # OCR 文本（脱敏后，供 RAG；SPEC 阶段四 私有化 OCR）
    ocr_text_sanitized: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 向量列（pgvector；document_chunks 表做细粒度分片，此处留文档级摘要向量）
    summary_embedding = mapped_column(Text, nullable=True)  # pgvector.Vector(1024) 由迁移建真实类型

    case: Mapped[Case] = relationship("Case", back_populates="documents")


# ================= 法律本体 & 知识库（SPEC 1.3.3 / 1.3.4，阶段二） =================


class OntologyEntity(Base):
    """标准化法律本体实体（AI 禁止自定义术语，一切推理映射到此库）"""

    __tablename__ = "ontology_entities"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("ont_"))
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    definition: Mapped[str] = mapped_column(Text, nullable=False)
    aliases: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON 数组
    version: Mapped[str] = mapped_column(String(16), nullable=False, default="1.0")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class OntologyRelation(Base):
    """本体关系三元组（主体-谓词-客体）"""

    __tablename__ = "ontology_relations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("rel_"))
    subject_code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    predicate: Mapped[str] = mapped_column(String(64), nullable=False)
    object_code: Mapped[str] = mapped_column(String(64), nullable=False)
    constraint_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LawArticle(Base):
    """法规条款（铁律②：失效法条禁参与推理 —— validity 为硬过滤字段；status 为运营发布状态）"""

    __tablename__ = "law_articles"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("law_"))
    law_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    law_code: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    article_no: Mapped[str] = mapped_column(String(32), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    validity: Mapped[str] = mapped_column(String(16), nullable=False, index=True)  # effective/repealed/amended
    effective_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    repeal_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    repealed_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source: Mapped[str | None] = mapped_column(String(255), nullable=True)
    version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    raw_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str | None] = mapped_column(
        String(16), nullable=True, index=True
    )  # draft/pending_review/published/deprecated
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (UniqueConstraint("law_name", "article_no", name="uq_law_article"),)


class LawVersion(Base):
    """法规版本链（KB-04 引用溯源：公布/施行/时效/现行标记/来源链接）"""

    __tablename__ = "law_versions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("lv_"))
    law_name: Mapped[str] = mapped_column(String(255), nullable=False)
    law_code: Mapped[str] = mapped_column(String(64), nullable=False)
    version_label: Mapped[str] = mapped_column(String(64), nullable=False)
    publish_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    effective_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    validity: Mapped[str] = mapped_column(String(16), nullable=False, default="effective")
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    source_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    pkulaw_doc_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    raw_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (UniqueConstraint("law_code", "version_label", name="uq_law_version"),)


class Precedent(Base):
    """判例库（北大法宝来源仅存案号/题录/裁判结构段摘要 + 原文链接，不存整篇文书）"""

    __tablename__ = "precedents"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("pre_"))
    case_no: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    court: Mapped[str] = mapped_column(String(128), nullable=False)
    judgment_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    holding: Mapped[str | None] = mapped_column(Text, nullable=True)
    validity: Mapped[str] = mapped_column(String(16), nullable=False, default="effective")
    source_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    case_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    trial_level: Mapped[str | None] = mapped_column(String(32), nullable=True)
    keywords: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON 数组
    version: Mapped[str | None] = mapped_column(String(16), nullable=True, default="1.0")
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, server_default=func.now()
    )
    status: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    raw_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DocTemplate(Base):
    """文书模板库（{{占位符}} 模板，DraftAgent 填充；版本链+回滚）"""

    __tablename__ = "doc_templates"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("tpl_"))
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    doc_type: Mapped[str] = mapped_column(String(32), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    required_fields: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON 数组
    version: Mapped[str] = mapped_column(String(16), nullable=False, default="1.0")
    status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, server_default=func.now()
    )
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    change_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    prev_version_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RiskRule(Base):
    """风险规则库（RiskAgent 规则引擎依据）"""

    __tablename__ = "risk_rules"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("risk_"))
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    rule_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    pattern: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    suggestion: Mapped[str] = mapped_column(Text, nullable=False)
    law_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    version: Mapped[str | None] = mapped_column(String(16), nullable=True, default="1.0")
    source: Mapped[str | None] = mapped_column(String(255), nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, server_default=func.now()
    )
    status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KbChangeLog(Base):
    """知识运营变更日志（双人复核与模板回滚留痕，同时写审计链）"""

    __tablename__ = "kb_change_logs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("kbc_"))
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    diff_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    operator_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reviewer_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    trace_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class KbChunk(Base):
    """知识向量块（RAG 检索单元；source_id 为强制溯源 ID；失效内容检索层拦截）"""

    __tablename__ = "kb_chunks"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("kb_"))
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)  # law/precedent/template/risk_rule
    source_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    chunk_text: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list] = mapped_column(VectorOrText(), nullable=False)
    validity: Mapped[str] = mapped_column(String(16), nullable=False, default="effective")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AgentRun(TenantScoped, Base):
    """Agent 运行记录（幂等键唯一；断点续跑与审计依据）"""

    __tablename__ = "agent_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("run_"))
    case_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    agent_name: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # running/success/failed/degraded
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    model_meta: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# ================= 审计层（SPEC 1.4.2 全链路审计，不可篡改） =================


class AuditLog(TenantScoped, Base):
    """
    哈希链式审计日志：
    - prev_hash 指向上一条记录的 record_hash，形成链
    - record_hash = sha256(prev_hash + 标准化字段)
    - INSERT ONLY：应用层禁止 UPDATE/DELETE（迁移加触发器防护）
    """

    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer(), "sqlite"), primary_key=True, autoincrement=True
    )
    trace_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)  # 链路追踪 ID
    actor_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)  # 操作人
    actor_role: Mapped[str | None] = mapped_column(String(32), nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)  # e.g. LOGIN/CASE_READ
    resource_type: Mapped[str | None] = mapped_column(String(32), nullable=True)  # case/document/user
    resource_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(255), nullable=True)
    request_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    request_method: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # 结果状态：success / denied / error —— 越权拦截也必须留痕
    result: Mapped[str] = mapped_column(String(16), nullable=False, default="success")
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON 字符串，脱敏后
    data_level: Mapped[DataLevel | None] = mapped_column(pg_enum(DataLevel), nullable=True)
    # 哈希链
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    record_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

    __table_args__ = (Index("ix_audit_actor_action_time", "actor_id", "action", "created_at"),)


# ================= 阶段四：电子签章验签留痕 =================


class SealRecord(TenantScoped, Base):
    """签章验证记录（INSERT ONLY，验签留痕：谁/何时/哪个文件/哪枚章）"""

    __tablename__ = "seal_records"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("seal_"))
    org_name: Mapped[str] = mapped_column(String(128), nullable=False)
    seal_no: Mapped[str] = mapped_column(String(64), nullable=False)
    signer: Mapped[str] = mapped_column(String(64), nullable=False)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    file_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    algorithm: Mapped[str] = mapped_column(String(16), nullable=False, default="SHA256")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


# ================= 阶段四：Alipay 支付订单 =================


class PaymentOrder(TenantScoped, TimestampMixin, Base):
    """支付宝订单（沙箱/模拟模式，正式上线需商户签约换钥）"""

    __tablename__ = "payment_orders"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("pay_"))
    order_no: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    case_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    client_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    amount: Mapped[float] = mapped_column(sa_types.Numeric(12, 2), nullable=False)  # 元
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False, index=True)
    trade_no: Mapped[str | None] = mapped_column(String(64), nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # V3.0 R2-08：退款/关单/发票闭环
    refund_no: Mapped[str | None] = mapped_column(String(64), nullable=True)
    refund_amount: Mapped[Decimal | None] = mapped_column(sa_types.Numeric(12, 2), nullable=True)
    refund_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    invoice_title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    invoice_tax_no: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)


# ================= 阶段四：CRM =================


class ClientProfile(TenantScoped, TimestampMixin, Base):
    """客户档案扩展（来源/关注领域/等级/负责人）"""

    __tablename__ = "client_profiles"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("prof_"))
    client_id: Mapped[str] = mapped_column(String(64), ForeignKey("clients.id"), unique=True, nullable=False)
    source_channel: Mapped[str] = mapped_column(String(16), default="other", nullable=False)
    focus_areas: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON 数组
    tier: Mapped[str] = mapped_column(String(8), default="C", nullable=False)
    owner_user_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("users.id"), nullable=True, index=True)
    last_contact_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("ix_crm_profile_owner", "owner_user_id", "tier"),)


class ClientContact(TenantScoped, Base):
    """客户联系人（姓名/电话/邮箱涉密加密）"""

    __tablename__ = "client_contacts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("ct_"))
    client_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    phone_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    email_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    title: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class ClientTimeline(TenantScoped, Base):
    """客户时间线（只追加 + 独立哈希链，PG 触发器禁 UPDATE/DELETE）"""

    __tablename__ = "client_timeline"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("tl_"))
    client_id: Mapped[str] = mapped_column(String(64), ForeignKey("clients.id"), nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    content_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    actor_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("users.id"), nullable=True)
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    record_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Ticket(TenantScoped, TimestampMixin, Base):
    """客服工单（状态机：open→accepted→resolved→closed / open→rejected）"""

    __tablename__ = "tickets"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("tkt_"))
    ticket_no: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    client_id: Mapped[str] = mapped_column(String(64), ForeignKey("clients.id"), nullable=False, index=True)
    case_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("cases.id"), nullable=True, index=True)
    type: Mapped[str] = mapped_column(String(16), nullable=False)  # consult/complaint/service
    status: Mapped[str] = mapped_column(String(16), default="open", nullable=False, index=True)
    priority: Mapped[str] = mapped_column(String(8), default="mid", nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    assigned_to: Mapped[str | None] = mapped_column(String(64), ForeignKey("users.id"), nullable=True, index=True)
    created_by: Mapped[str] = mapped_column(String(64), ForeignKey("users.id"), nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("ix_tickets_status_type", "status", "type"),)


class TicketEvent(TenantScoped, Base):
    """工单流转事件（审计用，谁在何时做了什么）"""

    __tablename__ = "ticket_events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("tev_"))
    ticket_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    from_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    to_status: Mapped[str] = mapped_column(String(16), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    actor_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Followup(TenantScoped, TimestampMixin, Base):
    """回访任务（结案自动创建，3 日内跟进）"""

    __tablename__ = "followups"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("fup_"))
    client_id: Mapped[str] = mapped_column(String(64), ForeignKey("clients.id"), nullable=False, index=True)
    case_id: Mapped[str] = mapped_column(String(64), ForeignKey("cases.id"), unique=True, nullable=False)
    assigned_to: Mapped[str | None] = mapped_column(String(64), ForeignKey("users.id"), nullable=True, index=True)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False, index=True)


class FollowupRecord(TenantScoped, Base):
    """回访记录（满意度 1-5 分）"""

    __tablename__ = "followup_records"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("fur_"))
    followup_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("followups.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    method: Mapped[str] = mapped_column(String(16), nullable=False)  # phone/wechat/visit
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    satisfaction_score: Mapped[int] = mapped_column(Integer, nullable=False)
    recorded_by: Mapped[str | None] = mapped_column(String(64), ForeignKey("users.id"), nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


# ================= V3.0 数字员工（AI 律师助理，内部受控） =================


class DigitalStaffSession(TenantScoped, TimestampMixin, Base):
    """数字员工会话（绑定案件与创建人；仅内部受控辅助，不产生交付终态）"""

    __tablename__ = "digital_staff_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("dss_"))
    role_code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    case_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False, index=True)
    trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    handoff_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)


class DigitalStaffMessage(TenantScoped, Base):
    """数字员工消息（用户/助手；结果、引用、模型元数据分列留痕）"""

    __tablename__ = "digital_staff_messages"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("dsm_"))
    session_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(16), nullable=False)  # user / assistant
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    citations_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    model_meta_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    escalated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (UniqueConstraint("session_id", "request_id", name="uq_dsm_session_request"),)


class DigitalStaffHandoff(TenantScoped, TimestampMixin, Base):
    """数字员工转人工待办（独立于 LangGraph 终审 interrupt，不触发案件交付恢复）"""

    __tablename__ = "digital_staff_handoffs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("dsh_"))
    session_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    role_code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    case_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)  # Fernet 密文
    status: Mapped[str] = mapped_column(String(16), default="open", index=True, nullable=False)  # open / resolved
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    resolved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)  # Fernet 密文
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (UniqueConstraint("session_id", name="uq_dsh_session_id"),)


# ================= V3.0 R3-03 通知中心 =================


class Notification(TenantScoped, Base):
    """站内通知（按收件人隔离；dedup_key 防同一事件重复轰炸；正文仅存脱敏摘要）"""

    __tablename__ = "notifications"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("ntf_"))
    recipient_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    link_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    case_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    dedup_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

    __table_args__ = (UniqueConstraint("recipient_id", "dedup_key", name="uq_notification_recipient_dedup"),)


class NotificationEmailDelivery(TenantScoped, TimestampMixin, Base):
    """可选邮件投递队列（失败退避重试，支持人工重发）"""

    __tablename__ = "notification_email_deliveries"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("eml_"))
    notification_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("notifications.id", ondelete="CASCADE"), nullable=False, index=True
    )
    to_email: Mapped[str] = mapped_column(String(255), nullable=False)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default="pending", nullable=False, index=True
    )  # pending/sent/failed/skipped
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# ================= V3.0 R3-07 LLM 用量与告警 =================


class LlmUsageRecord(TenantScoped, Base):
    """LLM 单次调用用量明细（成本看板与解析失败/兜底漂移监测的数据源）"""

    __tablename__ = "llm_usage_records"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("llu_"))
    case_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    agent_name: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    model: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    tier: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cost_cny: Mapped[Decimal] = mapped_column(sa_types.Numeric(12, 6), default=0, nullable=False)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fallback: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    mock: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    json_parse_error: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )


class OpsAlertEvent(TenantScoped, Base):
    """成本/预算/漂移阈值告警事件（dedup_key 防止同一周期重复告警）"""

    __tablename__ = "ops_alert_events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("alt_"))
    kind: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    severity: Mapped[str] = mapped_column(String(16), default="warning", nullable=False)
    metric_value: Mapped[float] = mapped_column(sa_types.Float, nullable=False)
    threshold: Mapped[float] = mapped_column(sa_types.Float, nullable=False)
    message: Mapped[str] = mapped_column(String(500), nullable=False)
    dedup_key: Mapped[str] = mapped_column(String(160), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )


# ================= V3.0 R3-01 文书工作台 =================


class DocumentWorkspace(TenantScoped, TimestampMixin, Base):
    """文书工作稿（version 乐观锁；终审绑定 final_content_sha256，内容再变更自动失效）"""

    __tablename__ = "document_workspaces"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("ws_"))
    case_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("cases.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    doc_type: Mapped[str] = mapped_column(String(32), default="indictment", nullable=False)
    content: Mapped[str] = mapped_column(Text, default="", nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="draft", nullable=False, index=True)  # draft / finalized
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    final_version_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    final_content_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    finalized_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)


class DocumentVersion(TenantScoped, Base):
    """文书历史版本快照（只追加，供回看与 diff）"""

    __tablename__ = "document_versions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("dvr_"))
    workspace_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (UniqueConstraint("workspace_id", "version", name="uq_doc_version_ws_ver"),)


class DocumentAnnotation(TenantScoped, Base):
    """文书批注（锚定版本与原文片段，可标记已解决/重开）"""

    __tablename__ = "document_annotations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("dva_"))
    workspace_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    quote: Mapped[str | None] = mapped_column(String(512), nullable=True)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="open", nullable=False, index=True)  # open / resolved
    author_id: Mapped[str] = mapped_column(String(64), nullable=False)
    resolved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=utcnow, nullable=False
    )


class DocumentSuggestion(TenantScoped, Base):
    """AI/规则修改建议（逐条采纳/拒绝；采纳应用乐观锁并写新版本快照）"""

    __tablename__ = "document_suggestions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("dvs_"))
    workspace_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    base_version: Mapped[int] = mapped_column(Integer, nullable=False)
    anchor_text: Mapped[str] = mapped_column(String(512), nullable=False)
    suggestion_text: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String(32), default="ai", nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default="pending", nullable=False, index=True
    )  # pending/accepted/rejected
    decided_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


# ================= R3-02 上传入卷与证据清单 =================


class EvidenceItem(TenantScoped, TimestampMixin, Base):
    """证据清单条目：关联案件与 CaseDocument，记录 OCR 进度/置信度/结构化结果与重试"""

    __tablename__ = "evidence_items"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("evd_"))
    case_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("cases.id", ondelete="CASCADE"), nullable=False, index=True
    )
    document_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("case_documents.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    evidence_type: Mapped[str] = mapped_column(String(32), default="书证材料", nullable=False)
    # pending / processing / completed / needs_review / failed
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False, index=True)
    progress: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    confidence: Mapped[float | None] = mapped_column(sa_types.Float, nullable=True)
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    structured_json: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON 字符串（SQLite/PG 通用）
    page_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ocr_provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)


# ================= R3-04 客户门户绑定 =================


class ClientPortalAccount(TenantScoped, Base):
    """客户门户账号绑定：独立 client 角色用户 ↔ 客户档案（不复用内部 case_members）"""

    __tablename__ = "client_portal_accounts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("cpa_"))
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    client_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True
    )
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (UniqueConstraint("user_id", "client_id", name="uq_portal_user_client"),)


# ================= 模型迁移说明 =================
# 初始迁移由 alembic 生成；pgvector 类型与 INSERT ONLY 触发器在迁移中处理
# （保证 SQLite 单测环境可降级运行）
