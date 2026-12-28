"""数字员工加固（D1-D3 闭环）：对话幂等键与独立人工接管待办表

Revision ID: 0009_digital_staff_hardening
Revises: 0008_digital_staff
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0009_digital_staff_hardening"
down_revision = "0008_digital_staff"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("digital_staff_messages") as batch:
        batch.add_column(sa.Column("request_id", sa.String(64), nullable=True))
        batch.create_unique_constraint("uq_dsm_session_request", ["session_id", "request_id"])

    op.create_table(
        "digital_staff_handoffs",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("session_id", sa.String(64), nullable=False),
        sa.Column("role_code", sa.String(64), nullable=False),
        sa.Column("case_id", sa.String(64), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), server_default="open", nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("resolved_by", sa.String(64), nullable=True),
        sa.Column("resolution_note", sa.Text(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("session_id", name="uq_dsh_session_id"),
    )
    op.create_index("ix_digital_staff_handoffs_session_id", "digital_staff_handoffs", ["session_id"])
    op.create_index("ix_digital_staff_handoffs_role_code", "digital_staff_handoffs", ["role_code"])
    op.create_index("ix_digital_staff_handoffs_case_id", "digital_staff_handoffs", ["case_id"])
    op.create_index("ix_digital_staff_handoffs_status", "digital_staff_handoffs", ["status"])


def downgrade() -> None:
    op.drop_index("ix_digital_staff_handoffs_status", table_name="digital_staff_handoffs")
    op.drop_index("ix_digital_staff_handoffs_case_id", table_name="digital_staff_handoffs")
    op.drop_index("ix_digital_staff_handoffs_role_code", table_name="digital_staff_handoffs")
    op.drop_index("ix_digital_staff_handoffs_session_id", table_name="digital_staff_handoffs")
    op.drop_table("digital_staff_handoffs")
    with op.batch_alter_table("digital_staff_messages") as batch:
        batch.drop_constraint("uq_dsm_session_request", type_="unique")
        batch.drop_column("request_id")
