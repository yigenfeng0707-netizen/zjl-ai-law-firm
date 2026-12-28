"""R3 上线能力：通知中心、LLM 用量/告警、文书工作台版本与批注

Revision ID: 0010_r3_ops_workbench
Revises: 0009_digital_staff_hardening
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0010_r3_ops_workbench"
down_revision = "0009_digital_staff_hardening"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "notifications",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("recipient_id", sa.String(64), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("type", sa.String(32), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("link_url", sa.String(512), nullable=True),
        sa.Column("case_id", sa.String(64), nullable=True),
        sa.Column("dedup_key", sa.String(160), nullable=True),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("recipient_id", "dedup_key", name="uq_notification_recipient_dedup"),
    )
    for col in ("recipient_id", "type", "case_id", "created_at"):
        op.create_index(f"ix_notifications_{col}", "notifications", [col])

    op.create_table(
        "notification_email_deliveries",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "notification_id",
            sa.String(64),
            sa.ForeignKey("notifications.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("to_email", sa.String(255), nullable=False),
        sa.Column("subject", sa.String(255), nullable=False),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default="3", nullable=False),
        sa.Column("last_error", sa.String(500), nullable=True),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_notification_email_deliveries_notification_id", "notification_email_deliveries", ["notification_id"])
    op.create_index("ix_notification_email_deliveries_status", "notification_email_deliveries", ["status"])
    op.create_index("ix_notification_email_deliveries_next_retry_at", "notification_email_deliveries", ["next_retry_at"])

    op.create_table(
        "llm_usage_records",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("case_id", sa.String(64), nullable=True),
        sa.Column("trace_id", sa.String(64), nullable=True),
        sa.Column("tenant_id", sa.String(64), server_default="default", nullable=False),
        sa.Column("agent_name", sa.String(64), nullable=True),
        sa.Column("model", sa.String(64), nullable=False),
        sa.Column("tier", sa.String(32), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("completion_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("total_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cost_cny", sa.Numeric(12, 6), server_default="0", nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("fallback", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("mock", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("json_parse_error", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    for col in ("case_id", "trace_id", "tenant_id", "agent_name", "model", "tier", "created_at"):
        op.create_index(f"ix_llm_usage_records_{col}", "llm_usage_records", [col])

    op.create_table(
        "ops_alert_events",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("severity", sa.String(16), server_default="warning", nullable=False),
        sa.Column("metric_value", sa.Float(), nullable=False),
        sa.Column("threshold", sa.Float(), nullable=False),
        sa.Column("message", sa.String(500), nullable=False),
        sa.Column("dedup_key", sa.String(160), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("dedup_key", name="uq_ops_alert_dedup_key"),
    )
    op.create_index("ix_ops_alert_events_kind", "ops_alert_events", ["kind"])
    op.create_index("ix_ops_alert_events_created_at", "ops_alert_events", ["created_at"])

    op.create_table(
        "document_workspaces",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("case_id", sa.String(64), sa.ForeignKey("cases.id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("doc_type", sa.String(32), server_default="indictment", nullable=False),
        sa.Column("content", sa.Text(), server_default="", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("status", sa.String(24), server_default="draft", nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("final_version_id", sa.String(64), nullable=True),
        sa.Column("final_content_sha256", sa.String(64), nullable=True),
        sa.Column("finalized_by", sa.String(64), nullable=True),
        sa.Column("finalized_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_document_workspaces_case_id", "document_workspaces", ["case_id"])
    op.create_index("ix_document_workspaces_status", "document_workspaces", ["status"])

    op.create_table(
        "document_versions",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(64),
            sa.ForeignKey("document_workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("note", sa.String(255), nullable=True),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("workspace_id", "version", name="uq_doc_version_ws_ver"),
    )
    op.create_index("ix_document_versions_workspace_id", "document_versions", ["workspace_id"])

    op.create_table(
        "document_annotations",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(64),
            sa.ForeignKey("document_workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("quote", sa.String(512), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), server_default="open", nullable=False),
        sa.Column("author_id", sa.String(64), nullable=False),
        sa.Column("resolved_by", sa.String(64), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_document_annotations_workspace_id", "document_annotations", ["workspace_id"])
    op.create_index("ix_document_annotations_status", "document_annotations", ["status"])

    op.create_table(
        "document_suggestions",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(64),
            sa.ForeignKey("document_workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("base_version", sa.Integer(), nullable=False),
        sa.Column("anchor_text", sa.String(512), nullable=False),
        sa.Column("suggestion_text", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("source", sa.String(32), server_default="ai", nullable=False),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False),
        sa.Column("decided_by", sa.String(64), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_document_suggestions_workspace_id", "document_suggestions", ["workspace_id"])
    op.create_index("ix_document_suggestions_status", "document_suggestions", ["status"])


def downgrade() -> None:
    op.drop_index("ix_document_suggestions_status", table_name="document_suggestions")
    op.drop_index("ix_document_suggestions_workspace_id", table_name="document_suggestions")
    op.drop_table("document_suggestions")

    op.drop_index("ix_document_annotations_status", table_name="document_annotations")
    op.drop_index("ix_document_annotations_workspace_id", table_name="document_annotations")
    op.drop_table("document_annotations")

    op.drop_index("ix_document_versions_workspace_id", table_name="document_versions")
    op.drop_table("document_versions")

    op.drop_index("ix_document_workspaces_status", table_name="document_workspaces")
    op.drop_index("ix_document_workspaces_case_id", table_name="document_workspaces")
    op.drop_table("document_workspaces")

    op.drop_index("ix_ops_alert_events_created_at", table_name="ops_alert_events")
    op.drop_index("ix_ops_alert_events_kind", table_name="ops_alert_events")
    op.drop_table("ops_alert_events")

    for col in ("created_at", "tier", "model", "agent_name", "tenant_id", "trace_id", "case_id"):
        op.drop_index(f"ix_llm_usage_records_{col}", table_name="llm_usage_records")
    op.drop_table("llm_usage_records")

    op.drop_index("ix_notification_email_deliveries_next_retry_at", table_name="notification_email_deliveries")
    op.drop_index("ix_notification_email_deliveries_status", table_name="notification_email_deliveries")
    op.drop_index("ix_notification_email_deliveries_notification_id", table_name="notification_email_deliveries")
    op.drop_table("notification_email_deliveries")

    for col in ("created_at", "case_id", "type", "recipient_id"):
        op.drop_index(f"ix_notifications_{col}", table_name="notifications")
    op.drop_table("notifications")
