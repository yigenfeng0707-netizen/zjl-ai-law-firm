"""initial schema: RBAC + 案件 + 审计日志

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-21

SPEC 阶段一：完整数据表创建、索引优化、外键约束、字段加密（应用层）、
pgvector 扩展、审计日志 INSERT ONLY 触发器。
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    dialect = op.get_bind().dialect.name

    # ---- pgvector 扩展（PostgreSQL 专用） ----
    if dialect == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
        op.execute('CREATE EXTENSION IF NOT EXISTS "pgcrypto"')

    # ================= RBAC =================
    op.create_table(
        "users",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("username", sa.String(64), nullable=False),
        sa.Column("email", sa.String(128), nullable=False),
        sa.Column("phone_encrypted", sa.Text(), nullable=True),
        sa.Column("real_name_encrypted", sa.Text(), nullable=True),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("license_no_encrypted", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("is_locked", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("username", name="uq_users_username"),
        sa.UniqueConstraint("email", name="uq_users_email"),
        sa.CheckConstraint("length(username) >= 3", name="ck_users_username_len"),
    )
    op.create_index("ix_users_username", "users", ["username"])
    op.create_index("ix_users_email", "users", ["email"])

    op.create_table(
        "roles",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("code", sa.String(32), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("description", sa.String(255), nullable=True),
        sa.Column("is_builtin", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.UniqueConstraint("code", name="uq_roles_code"),
    )

    op.create_table(
        "permissions",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("description", sa.String(255), nullable=True),
        sa.UniqueConstraint("code", name="uq_permissions_code"),
    )

    op.create_table(
        "user_roles",
        sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("role_id", sa.Integer(), sa.ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("granted_by", sa.String(64), nullable=True),
        sa.Column("granted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "role_permissions",
        sa.Column("role_id", sa.Integer(), sa.ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("permission_id", sa.Integer(), sa.ForeignKey("permissions.id", ondelete="CASCADE"), primary_key=True),
    )

    # ================= 客户/案件 =================
    op.create_table(
        "clients",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("name_encrypted", sa.Text(), nullable=False),
        sa.Column("id_card_encrypted", sa.Text(), nullable=True),
        sa.Column("contact_encrypted", sa.Text(), nullable=True),
        sa.Column("org_name", sa.String(255), nullable=True),
        sa.Column("is_enterprise", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "level",
            sa.Enum("public", "internal", "secret", name="datalevel"),
            nullable=False,
            server_default="secret",
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "cases",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("case_no", sa.String(64), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("client_id", sa.String(64), sa.ForeignKey("clients.id", ondelete="RESTRICT"), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "intake", "conflict", "triage", "analyzing", "drafting",
                "review", "lawyer_review", "delivered", "archived", "blocked",
                name="casestatus",
            ),
            nullable=False,
            server_default="intake",
        ),
        sa.Column(
            "risk_level",
            sa.Enum("low", "medium", "high", "critical", name="caserisklevel"),
            nullable=False,
            server_default="medium",
        ),
        sa.Column("force_manual", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "level",
            sa.Enum("public", "internal", "secret", name="datalevel"),
            nullable=False,
            server_default="secret",
        ),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("case_no", name="uq_cases_case_no"),
    )
    op.create_index("ix_cases_status", "cases", ["status"])
    op.create_index("ix_cases_status_risk", "cases", ["status", "risk_level"])

    op.create_table(
        "case_members",
        sa.Column("case_id", sa.String(64), sa.ForeignKey("cases.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("role_in_case", sa.String(32), nullable=False),
        sa.Column("can_read", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("can_write", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("can_approve", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("case_id", "user_id", name="uq_case_member"),
    )

    op.create_table(
        "case_documents",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("case_id", sa.String(64), sa.ForeignKey("cases.id", ondelete="CASCADE"), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("object_key", sa.String(512), nullable=False),
        sa.Column("content_type", sa.String(128), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column(
            "level",
            sa.Enum("public", "internal", "secret", name="datalevel"),
            nullable=False,
            server_default="secret",
        ),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("ocr_text_sanitized", sa.Text(), nullable=True),
        # pgvector 向量列（PostgreSQL 下真实类型；其他方言降级为 Text 占位）
        sa.Column(
            "summary_embedding",
            postgresql.JSONB() if dialect == "postgresql" else sa.Text(),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_case_documents_case_id", "case_documents", ["case_id"])

    if dialect == "postgresql":
        # 向上兼容：把占位列改为真实 vector 类型并建立 HNSW 索引
        op.execute("ALTER TABLE case_documents ALTER COLUMN summary_embedding TYPE vector(1024) USING NULL")
        op.execute(
            "CREATE INDEX ix_case_documents_embedding_hnsw ON case_documents "
            "USING hnsw (summary_embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)"
        )

    # ================= 审计日志（哈希链 + INSERT ONLY） =================
    op.create_table(
        "audit_logs",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("trace_id", sa.String(64), nullable=False),
        sa.Column("actor_id", sa.String(64), nullable=True),
        sa.Column("actor_role", sa.String(32), nullable=True),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("resource_type", sa.String(32), nullable=True),
        sa.Column("resource_id", sa.String(64), nullable=True),
        sa.Column("ip", sa.String(64), nullable=True),
        sa.Column("user_agent", sa.String(255), nullable=True),
        sa.Column("request_path", sa.String(255), nullable=True),
        sa.Column("request_method", sa.String(16), nullable=True),
        sa.Column("result", sa.String(16), nullable=False, server_default="success"),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column(
            "data_level",
            sa.Enum("public", "internal", "secret", name="datalevel"),
            nullable=True,
        ),
        # 哈希链
        sa.Column("prev_hash", sa.String(64), nullable=False),
        sa.Column("record_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("record_hash", name="uq_audit_record_hash"),
    )
    op.create_index("ix_audit_trace_id", "audit_logs", ["trace_id"])
    op.create_index("ix_audit_actor_id", "audit_logs", ["actor_id"])
    op.create_index("ix_audit_action", "audit_logs", ["action"])
    op.create_index("ix_audit_resource_id", "audit_logs", ["resource_id"])
    op.create_index("ix_audit_created_at", "audit_logs", ["created_at"])
    op.create_index("ix_audit_prev_hash", "audit_logs", ["prev_hash"])
    op.create_index("ix_audit_actor_action_time", "audit_logs", ["actor_id", "action", "created_at"])

    if dialect == "postgresql":
        # SPEC 1.4.2：审计日志不可篡改 —— 禁止 UPDATE/DELETE
        op.execute(
            """
            CREATE OR REPLACE FUNCTION zjl_audit_immutable() RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'audit_logs 为只追加表，禁止 % 操作', TG_OP;
            END;
            $$ LANGUAGE plpgsql;
            """
        )
        op.execute(
            "CREATE TRIGGER trg_audit_no_update BEFORE UPDATE ON audit_logs "
            "FOR EACH ROW EXECUTE FUNCTION zjl_audit_immutable()"
        )
        op.execute(
            "CREATE TRIGGER trg_audit_no_delete BEFORE DELETE ON audit_logs "
            "FOR EACH ROW EXECUTE FUNCTION zjl_audit_immutable()"
        )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS trg_audit_no_delete ON audit_logs")
        op.execute("DROP TRIGGER IF EXISTS trg_audit_no_update ON audit_logs")
        op.execute("DROP FUNCTION IF EXISTS zjl_audit_immutable()")
        op.execute("DROP INDEX IF EXISTS ix_case_documents_embedding_hnsw")
    op.drop_table("audit_logs")
    op.drop_table("case_documents")
    op.drop_table("case_members")
    op.drop_table("cases")
    op.drop_table("clients")
    op.drop_table("role_permissions")
    op.drop_table("user_roles")
    op.drop_table("permissions")
    op.drop_table("roles")
    op.drop_table("users")
    # 枚举类型随表级联清理在部分方言需手动执行；保留类型可避免回滚冲突
