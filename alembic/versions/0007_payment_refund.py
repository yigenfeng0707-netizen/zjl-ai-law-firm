"""支付闭环（V3.0 R2-08）：退款/关单/发票字段

Revision ID: 0007_payment_refund
Revises: 0006_user_mfa
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0007_payment_refund"
down_revision = "0006_user_mfa"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("payment_orders") as batch:
        batch.add_column(sa.Column("refund_no", sa.String(64), nullable=True))
        batch.add_column(sa.Column("refund_amount", sa.Numeric(12, 2), nullable=True))
        batch.add_column(sa.Column("refund_reason", sa.String(255), nullable=True))
        batch.add_column(sa.Column("refunded_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("invoice_title", sa.String(255), nullable=True))
        batch.add_column(sa.Column("invoice_tax_no", sa.String(64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("payment_orders") as batch:
        batch.drop_column("invoice_tax_no")
        batch.drop_column("invoice_title")
        batch.drop_column("closed_at")
        batch.drop_column("refunded_at")
        batch.drop_column("refund_reason")
        batch.drop_column("refund_amount")
        batch.drop_column("refund_no")
