"""R4 多租户隔离：新增 tenants 主表 + 29 张业务表 tenant_id + cases 租户内编号唯一

Revision ID: 0012_r4_multi_tenant
Revises: 0011_r3_evidence_portal

兼容要点：
- 所有存量业务表以 server_default='default' 非空方式加列（PG11+ 元数据级默认值回填，不触发
  audit_logs / client_timeline 的禁 UPDATE 触发器），旧单租户数据自动归属 default 租户；
- cases 原全局唯一约束 uq_cases_case_no 改为 (tenant_id, case_no) 复合唯一 uq_cases_tenant_case_no。
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0012_r4_multi_tenant"
down_revision = "0011_r3_evidence_portal"
branch_labels = None
depends_on = None

DEFAULT_TENANT_ID = "default"

TENANT_TABLES: tuple[str, ...] = (
    "users",
    "clients",
    "cases",
    "case_members",
    "case_documents",
    "agent_runs",
    "audit_logs",
    "seal_records",
    "payment_orders",
    "client_profiles",
    "client_contacts",
    "client_timeline",
    "tickets",
    "ticket_events",
    "followups",
    "followup_records",
    "digital_staff_sessions",
    "digital_staff_messages",
    "digital_staff_handoffs",
    "notifications",
    "notification_email_deliveries",
    "llm_usage_records",
    "ops_alert_events",
    "document_workspaces",
    "document_versions",
    "document_annotations",
    "document_suggestions",
    "evidence_items",
    "client_portal_accounts",
)

# llm_usage_records 在 0010 中已建 tenant_id 及其索引，downgrade 时保留不删
_PREEXISTING_TENANT_TABLES = frozenset({"llm_usage_records"})


def _existing_columns(table: str) -> set[str]:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        rows = bind.execute(
            sa.text("SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = :t"),
            {"t": table},
        )
        return {r[0] for r in rows}
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def upgrade() -> None:
    op.create_table(
        "tenants",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("status", sa.String(16), server_default="active", nullable=False),
        sa.Column("max_cases", sa.Integer(), server_default="0", nullable=False),
        sa.Column("max_users", sa.Integer(), server_default="0", nullable=False),
        sa.Column("config_json", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_tenants_status", "tenants", ["status"])

    op.execute(
        sa.text(
            "INSERT INTO tenants (id, name, status, max_cases, max_users, created_at, updated_at) "
            "VALUES (:id, :name, 'active', 0, 0, now(), now()) ON CONFLICT (id) DO NOTHING"
        ).params(id=DEFAULT_TENANT_ID, name="默认律所（存量迁移）")
    )

    for table in TENANT_TABLES:
        existing = _existing_columns(table)
        if "tenant_id" not in existing:
            op.add_column(
                table,
                sa.Column("tenant_id", sa.String(64), server_default=DEFAULT_TENANT_ID, nullable=False),
            )
        idx_name = f"ix_{table}_tenant_id"
        existing_indexes = {i["name"] for i in sa.inspect(op.get_bind()).get_indexes(table)}
        if idx_name not in existing_indexes:
            op.create_index(idx_name, table, ["tenant_id"])

    # cases 案件编号：由全局唯一改为租户内唯一
    op.execute("ALTER TABLE cases DROP CONSTRAINT IF EXISTS uq_cases_case_no")
    op.execute("DROP INDEX IF EXISTS ix_cases_case_no")
    op.execute("DROP INDEX IF EXISTS uq_cases_case_no")
    op.create_index("ix_cases_case_no", "cases", ["case_no"], unique=False)
    op.create_unique_constraint("uq_cases_tenant_case_no", "cases", ["tenant_id", "case_no"])


def downgrade() -> None:
    op.drop_constraint("uq_cases_tenant_case_no", "cases", type_="unique")
    op.drop_index("ix_cases_case_no", table_name="cases")
    op.create_unique_constraint("uq_cases_case_no", "cases", ["case_no"])
    op.create_index("ix_cases_case_no", "cases", ["case_no"], unique=False)

    for table in TENANT_TABLES:
        if table in _PREEXISTING_TENANT_TABLES or "tenant_id" not in _existing_columns(table):
            continue
        idx_name = f"ix_{table}_tenant_id"
        existing_indexes = {i["name"] for i in sa.inspect(op.get_bind()).get_indexes(table)}
        if idx_name in existing_indexes:
            op.drop_index(idx_name, table_name=table)
        op.drop_column(table, "tenant_id")

    op.drop_index("ix_tenants_status", table_name="tenants")
    op.drop_table("tenants")
