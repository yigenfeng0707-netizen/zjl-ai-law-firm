"""TOTP MFA（V3.0 R2-04 / SPEC SEC-01）：users 增加 MFA 状态与密钥/恢复码哈希列

Revision ID: 0006_user_mfa
Revises: 0005_kb_ops
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0006_user_mfa"
down_revision = "0005_kb_ops"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("mfa_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.add_column(sa.Column("mfa_secret_encrypted", sa.Text(), nullable=True))
        batch.add_column(sa.Column("mfa_recovery_hashes", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.drop_column("mfa_recovery_hashes")
        batch.drop_column("mfa_secret_encrypted")
        batch.drop_column("mfa_enabled")
