"""律师注册复核：users.review_status（存量律师回填 approved）

Revision ID: 0004_lawyer_review
Revises: 0003_crm_payment
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004_lawyer_review"
down_revision = "0003_crm_payment"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("review_status", sa.String(16), nullable=True),
    )
    op.create_index("ix_users_review_status", "users", ["review_status"])
    # 存量律师（本功能上线前已有账号）默认视为已复核，避免锁死现有工作流
    op.execute(
        """
        UPDATE users SET review_status = 'approved'
        WHERE id IN (
            SELECT ur.user_id FROM user_roles ur
            JOIN roles r ON r.id = ur.role_id
            WHERE r.code = 'lawyer'
        )
        """
    )


def downgrade() -> None:
    op.drop_index("ix_users_review_status", table_name="users")
    op.drop_column("users", "review_status")
