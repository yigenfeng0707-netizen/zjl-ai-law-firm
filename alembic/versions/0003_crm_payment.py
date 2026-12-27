"""阶段四：电子签章验签留痕 + Alipay 支付订单 + CRM（客户档案/工单/回访）

Revision ID: 0003_crm_payment
Revises: 0002_knowledge
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_crm_payment"
down_revision = "0002_knowledge"
branch_labels = None
depends_on = None

def _dialect() -> str:
    return op.get_bind().dialect.name


def upgrade() -> None:
    # ================= 电子签章验签记录（INSERT ONLY） =================
    op.create_table(
        "seal_records",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("org_name", sa.String(128), nullable=False),
        sa.Column("seal_no", sa.String(64), nullable=False),
        sa.Column("signer", sa.String(64), nullable=False),
        sa.Column("file_sha256", sa.String(64), nullable=False, index=True),
        sa.Column("file_name", sa.String(255), nullable=True),
        sa.Column("algorithm", sa.String(16), nullable=False, default="SHA256"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )

    # ================= Alipay 支付订单 =================
    op.create_table(
        "payment_orders",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("order_no", sa.String(64), nullable=False, unique=True),  # ZJL-PAY-{...}
        sa.Column("case_id", sa.String(64), nullable=True, index=True),
        sa.Column("client_id", sa.String(64), nullable=True, index=True),
        sa.Column("subject", sa.String(255), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),  # 元
        sa.Column("status", sa.String(16), nullable=False, default="pending", index=True),
        # pending / paid / closed / refunded
        sa.Column("trade_no", sa.String(64), nullable=True),  # 支付宝交易号
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )

    # ================= CRM：客户档案扩展 =================
    op.create_table(
        "client_profiles",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("client_id", sa.String(64), sa.ForeignKey("clients.id"), nullable=False, unique=True),
        sa.Column("source_channel", sa.String(16), nullable=False, server_default="other"),
        sa.Column("focus_areas", sa.Text, nullable=True),  # JSON 数组
        sa.Column("tier", sa.String(8), nullable=False, server_default="C"),
        sa.Column("owner_user_id", sa.String(64), sa.ForeignKey("users.id"), nullable=True, index=True),
        sa.Column("last_contact_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_crm_profile_owner", "client_profiles", ["owner_user_id", "tier"])

    op.create_table(
        "client_contacts",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("client_id", sa.String(64), sa.ForeignKey("clients.id", ondelete="CASCADE"),
                  nullable=False, index=True),
        sa.Column("name_encrypted", sa.Text, nullable=False),
        sa.Column("phone_encrypted", sa.Text, nullable=True),
        sa.Column("email_encrypted", sa.Text, nullable=True),
        sa.Column("title", sa.String(64), nullable=True),
        sa.Column("is_primary", sa.Boolean, nullable=False, server_default=sa.text("false")),
    )

    # 客户时间线（只追加 + 独立哈希链）
    op.create_table(
        "client_timeline",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("client_id", sa.String(64), sa.ForeignKey("clients.id"), nullable=False, index=True),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("content_encrypted", sa.Text, nullable=False),
        sa.Column("actor_id", sa.String(64), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("prev_hash", sa.String(64), nullable=False),
        sa.Column("record_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )

    # ================= CRM：工单 =================
    op.create_table(
        "tickets",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("ticket_no", sa.String(64), nullable=False, unique=True, index=True),
        sa.Column("client_id", sa.String(64), sa.ForeignKey("clients.id"), nullable=False, index=True),
        sa.Column("case_id", sa.String(64), sa.ForeignKey("cases.id"), nullable=True, index=True),
        sa.Column("type", sa.String(16), nullable=False),  # consult/complaint/service
        sa.Column("status", sa.String(16), nullable=False, server_default="open", index=True),
        sa.Column("priority", sa.String(8), nullable=False, server_default="mid"),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("description_encrypted", sa.Text, nullable=False),
        sa.Column("assigned_to", sa.String(64), sa.ForeignKey("users.id"), nullable=True, index=True),
        sa.Column("created_by", sa.String(64), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_tickets_status_type", "tickets", ["status", "type"])

    op.create_table(
        "ticket_events",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("ticket_id", sa.String(64), sa.ForeignKey("tickets.id", ondelete="CASCADE"),
                  nullable=False, index=True),
        sa.Column("from_status", sa.String(16), nullable=True),
        sa.Column("to_status", sa.String(16), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("comment", sa.Text, nullable=True),
        sa.Column("actor_id", sa.String(64), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )

    # ================= CRM：回访 =================
    op.create_table(
        "followups",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("client_id", sa.String(64), sa.ForeignKey("clients.id"), nullable=False, index=True),
        sa.Column("case_id", sa.String(64), sa.ForeignKey("cases.id"), nullable=False, unique=True),
        sa.Column("assigned_to", sa.String(64), sa.ForeignKey("users.id"), nullable=True, index=True),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending", index=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )

    op.create_table(
        "followup_records",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("followup_id", sa.String(64), sa.ForeignKey("followups.id", ondelete="CASCADE"),
                  nullable=False, unique=True),
        sa.Column("method", sa.String(16), nullable=False),  # phone/wechat/visit
        sa.Column("summary", sa.Text, nullable=False),
        sa.Column("satisfaction_score", sa.Integer, nullable=False),
        sa.Column("recorded_by", sa.String(64), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("recorded_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )

    if _dialect() == "postgresql":
        # 客户时间线只追加（同 audit_logs 模式）
        op.execute("""
            CREATE OR REPLACE FUNCTION zjl_client_timeline_immutable() RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'client_timeline 为只追加表，禁止 % 操作', TG_OP;
            END;
            $$ LANGUAGE plpgsql;
        """)
        op.execute("CREATE TRIGGER trg_timeline_no_update BEFORE UPDATE ON client_timeline "
                   "FOR EACH ROW EXECUTE FUNCTION zjl_client_timeline_immutable()")
        op.execute("CREATE TRIGGER trg_timeline_no_delete BEFORE DELETE ON client_timeline "
                   "FOR EACH ROW EXECUTE FUNCTION zjl_client_timeline_immutable()")
        # 主联系人部分唯一索引
        op.execute("CREATE UNIQUE INDEX uq_contact_primary ON client_contacts (client_id) WHERE is_primary")


def downgrade() -> None:
    if _dialect() == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS trg_timeline_no_delete ON client_timeline")
        op.execute("DROP TRIGGER IF EXISTS trg_timeline_no_update ON client_timeline")
        op.execute("DROP FUNCTION IF EXISTS zjl_client_timeline_immutable()")
        op.execute("DROP INDEX IF EXISTS uq_contact_primary")
    op.drop_table("followup_records")
    op.drop_table("followups")
    op.drop_table("ticket_events")
    op.drop_table("tickets")
    op.drop_table("client_timeline")
    op.drop_table("client_contacts")
    op.drop_table("client_profiles")
    op.drop_table("payment_orders")
    op.drop_table("seal_records")
