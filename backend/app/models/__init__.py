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


# ================= RBAC 体系 =================


class User(TimestampMixin, Base):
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


class Client(TimestampMixin, Base):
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


class Case(TimestampMixin, Base):
    """案件（核心实体，全状态机流转）"""

    __tablename__ = "cases"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("case_"))
    case_no: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)  # 案件编号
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

    __table_args__ = (Index("ix_cases_status_risk", "status", "risk_level"),)


class CaseMember(TimestampMixin, Base):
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


class CaseDocument(TimestampMixin, Base):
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


class AgentRun(Base):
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


class AuditLog(Base):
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


class SealRecord(Base):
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


class PaymentOrder(TimestampMixin, Base):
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


class ClientProfile(TimestampMixin, Base):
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


class ClientContact(Base):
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


class ClientTimeline(Base):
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


class Ticket(TimestampMixin, Base):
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


class TicketEvent(Base):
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


class Followup(TimestampMixin, Base):
    """回访任务（结案自动创建，3 日内跟进）"""

    __tablename__ = "followups"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("fup_"))
    client_id: Mapped[str] = mapped_column(String(64), ForeignKey("clients.id"), nullable=False, index=True)
    case_id: Mapped[str] = mapped_column(String(64), ForeignKey("cases.id"), unique=True, nullable=False)
    assigned_to: Mapped[str | None] = mapped_column(String(64), ForeignKey("users.id"), nullable=True, index=True)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False, index=True)


class FollowupRecord(Base):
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


class DigitalStaffSession(TimestampMixin, Base):
    """数字员工会话（绑定案件与创建人；仅内部受控辅助，不产生交付终态）"""

    __tablename__ = "digital_staff_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: gen_id("dss_"))
    role_code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    case_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False, index=True)
    trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    handoff_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)


class DigitalStaffMessage(Base):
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


class DigitalStaffHandoff(TimestampMixin, Base):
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


# ================= 模型迁移说明 =================
# 初始迁移由 alembic 生成；pgvector 类型与 INSERT ONLY 触发器在迁移中处理
# （保证 SQLite 单测环境可降级运行）
