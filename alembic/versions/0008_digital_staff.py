"""数字员工（V3.0 D1）：会话与消息表

Revision ID: 0008_digital_staff
Revises: 0007_payment_refund
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0008_digital_staff"
down_revision = "0007_payment_refund"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "digital_staff_sessions",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("role_code", sa.String(64), nullable=False),
        sa.Column("case_id", sa.String(64), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("trace_id", sa.String(64), nullable=True),
        sa.Column("handoff_reason", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_dss_role_code", "digital_staff_sessions", ["role_code"])
    op.create_index("ix_dss_case_id", "digital_staff_sessions", ["case_id"])
    op.create_index("ix_dss_created_by", "digital_staff_sessions", ["created_by"])
    op.create_index("ix_dss_status", "digital_staff_sessions", ["status"])

    op.create_table(
        "digital_staff_messages",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("session_id", sa.String(64), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("content", sa.Text(), nullable=True),
        sa.Column("result_json", sa.Text(), nullable=True),
        sa.Column("citations_json", sa.Text(), nullable=True),
        sa.Column("model_meta_json", sa.Text(), nullable=True),
        sa.Column("escalated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_dsm_session_id", "digital_staff_messages", ["session_id"])


def downgrade() -> None:
    op.drop_index("ix_dsm_session_id", table_name="digital_staff_messages")
    op.drop_table("digital_staff_messages")
    op.drop_index("ix_dss_status", table_name="digital_staff_sessions")
    op.drop_index("ix_dss_created_by", table_name="digital_staff_sessions")
    op.drop_index("ix_dss_case_id", table_name="digital_staff_sessions")
    op.drop_index("ix_dss_role_code", table_name="digital_staff_sessions")
    op.drop_table("digital_staff_sessions")
