"""知识运营后台（T-15/T-16）：草稿态、版本链、来源溯源与变更审计

- law_articles/precedents/doc_templates/risk_rules 增加运营状态/版本/来源/复核字段
- 新增 law_versions（法规版本链，KB-04 溯源）、kb_change_logs（双人复核审计）
- 新增 kb:* 权限码由 seed_rbac 启动时幂等写入

Revision ID: 0005_kb_ops
Revises: 0004_lawyer_review
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0005_kb_ops"
down_revision = "0004_lawyer_review"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ---------- 法规条款 ----------
    with op.batch_alter_table("law_articles") as batch:
        for col, typ in [
            ("law_code", sa.String(64)),
            ("version", sa.String(32)),
            ("source_url", sa.String(512)),
            ("fetched_at", sa.DateTime(timezone=True)),
            ("raw_sha256", sa.String(64)),
            ("status", sa.String(16)),
            ("updated_at", sa.DateTime(timezone=True)),
            ("created_by", sa.String(64)),
            ("updated_by", sa.String(64)),
            ("reviewed_by", sa.String(64)),
            ("reviewed_at", sa.DateTime(timezone=True)),
        ]:
            batch.add_column(sa.Column(col, typ, nullable=True))
    op.execute("UPDATE law_articles SET status = 'published', law_code = law_name WHERE status IS NULL")
    op.create_index("ix_law_articles_status", "law_articles", ["status"])
    op.create_index("ix_law_articles_law_code", "law_articles", ["law_code"])

    # ---------- 法规版本链（KB-04） ----------
    op.create_table(
        "law_versions",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("law_name", sa.String(255), nullable=False),
        sa.Column("law_code", sa.String(64), nullable=False),
        sa.Column("version_label", sa.String(64), nullable=False),
        sa.Column("publish_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("effective_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("validity", sa.String(16), nullable=False, default="effective"),
        sa.Column("is_current", sa.Boolean, nullable=False, default=False),
        sa.Column("source_url", sa.String(512), nullable=True),
        sa.Column("pkulaw_doc_id", sa.String(64), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("raw_sha256", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("law_code", "version_label", name="uq_law_version"),
    )
    op.create_index("ix_law_versions_law_code", "law_versions", ["law_code"])

    # ---------- 判例 ----------
    with op.batch_alter_table("precedents") as batch:
        for col, typ in [
            ("source_url", sa.String(512)),
            ("case_type", sa.String(64)),
            ("trial_level", sa.String(32)),
            ("keywords", sa.Text),
            ("version", sa.String(16)),
            ("updated_at", sa.DateTime(timezone=True)),
            ("status", sa.String(16)),
            ("reviewed_by", sa.String(64)),
            ("reviewed_at", sa.DateTime(timezone=True)),
            ("created_by", sa.String(64)),
            ("updated_by", sa.String(64)),
            ("raw_sha256", sa.String(64)),
        ]:
            batch.add_column(sa.Column(col, typ, nullable=True))
    op.execute("UPDATE precedents SET status = 'published', version = '1.0' WHERE status IS NULL")
    op.create_index("ix_precedents_status", "precedents", ["status"])

    # ---------- 文书模板 ----------
    with op.batch_alter_table("doc_templates") as batch:
        for col, typ in [
            ("status", sa.String(16)),
            ("published_at", sa.DateTime(timezone=True)),
            ("updated_at", sa.DateTime(timezone=True)),
            ("created_by", sa.String(64)),
            ("updated_by", sa.String(64)),
            ("reviewed_by", sa.String(64)),
            ("reviewed_at", sa.DateTime(timezone=True)),
            ("change_note", sa.Text),
            ("prev_version_id", sa.String(64)),
        ]:
            batch.add_column(sa.Column(col, typ, nullable=True))
    op.execute("UPDATE doc_templates SET status = 'published' WHERE status IS NULL")

    # ---------- 风险规则 ----------
    with op.batch_alter_table("risk_rules") as batch:
        for col, typ in [
            ("version", sa.String(16)),
            ("source", sa.String(255)),
            ("updated_at", sa.DateTime(timezone=True)),
            ("status", sa.String(16)),
            ("reviewed_by", sa.String(64)),
            ("reviewed_at", sa.DateTime(timezone=True)),
            ("created_by", sa.String(64)),
            ("updated_by", sa.String(64)),
        ]:
            batch.add_column(sa.Column(col, typ, nullable=True))
    op.execute("UPDATE risk_rules SET status = 'published', version = '1.0' WHERE status IS NULL")

    # ---------- 运营变更日志 ----------
    op.create_table(
        "kb_change_logs",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("entity_type", sa.String(32), nullable=False),
        sa.Column("entity_id", sa.String(64), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("diff_json", sa.Text, nullable=True),
        sa.Column("operator_id", sa.String(64), nullable=True),
        sa.Column("reviewer_id", sa.String(64), nullable=True),
        sa.Column("trace_id", sa.String(128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_kb_change_logs_entity", "kb_change_logs", ["entity_type", "entity_id"])
    op.create_index("ix_kb_change_logs_created", "kb_change_logs", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_kb_change_logs_created", table_name="kb_change_logs")
    op.drop_index("ix_kb_change_logs_entity", table_name="kb_change_logs")
    op.drop_table("kb_change_logs")

    with op.batch_alter_table("risk_rules") as batch:
        for col in (
            "updated_by",
            "created_by",
            "reviewed_at",
            "reviewed_by",
            "status",
            "updated_at",
            "source",
            "version",
        ):
            batch.drop_column(col)
    with op.batch_alter_table("doc_templates") as batch:
        for col in (
            "prev_version_id",
            "change_note",
            "reviewed_at",
            "reviewed_by",
            "updated_by",
            "created_by",
            "updated_at",
            "published_at",
            "status",
        ):
            batch.drop_column(col)
    op.drop_index("ix_precedents_status", table_name="precedents")
    with op.batch_alter_table("precedents") as batch:
        for col in (
            "raw_sha256",
            "updated_by",
            "created_by",
            "reviewed_at",
            "reviewed_by",
            "status",
            "updated_at",
            "version",
            "keywords",
            "trial_level",
            "case_type",
            "source_url",
        ):
            batch.drop_column(col)
    op.drop_table("law_versions")
    op.drop_index("ix_law_articles_law_code", table_name="law_articles")
    op.drop_index("ix_law_articles_status", table_name="law_articles")
    with op.batch_alter_table("law_articles") as batch:
        for col in (
            "reviewed_at",
            "reviewed_by",
            "updated_by",
            "created_by",
            "updated_at",
            "status",
            "raw_sha256",
            "fetched_at",
            "source_url",
            "version",
            "law_code",
        ):
            batch.drop_column(col)
