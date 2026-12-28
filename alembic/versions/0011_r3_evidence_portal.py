"""R3 体验闭环：证据入卷（OCR 进度/重试/结构化）与客户门户账号绑定

Revision ID: 0011_r3_evidence_portal
Revises: 0010_r3_ops_workbench
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0011_r3_evidence_portal"
down_revision = "0010_r3_ops_workbench"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "evidence_items",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "case_id",
            sa.String(64),
            sa.ForeignKey("cases.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "document_id",
            sa.String(64),
            sa.ForeignKey("case_documents.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("evidence_type", sa.String(32), server_default="书证材料", nullable=False),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False),
        sa.Column("progress", sa.Integer(), server_default="0", nullable=False),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("needs_review", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("structured_json", sa.Text(), nullable=True),
        sa.Column("page_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("ocr_provider", sa.String(64), nullable=True),
        sa.Column("error_message", sa.String(500), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_evidence_items_case_id", "evidence_items", ["case_id"])
    op.create_index("ix_evidence_items_status", "evidence_items", ["status"])

    op.create_table(
        "client_portal_accounts",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "user_id",
            sa.String(64),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "client_id",
            sa.String(64),
            sa.ForeignKey("clients.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("user_id", "client_id", name="uq_portal_user_client"),
    )
    op.create_index("ix_client_portal_accounts_user_id", "client_portal_accounts", ["user_id"])
    op.create_index("ix_client_portal_accounts_client_id", "client_portal_accounts", ["client_id"])


def downgrade() -> None:
    op.drop_index("ix_client_portal_accounts_client_id", table_name="client_portal_accounts")
    op.drop_index("ix_client_portal_accounts_user_id", table_name="client_portal_accounts")
    op.drop_table("client_portal_accounts")
    op.drop_index("ix_evidence_items_status", table_name="evidence_items")
    op.drop_index("ix_evidence_items_case_id", table_name="evidence_items")
    op.drop_table("evidence_items")
