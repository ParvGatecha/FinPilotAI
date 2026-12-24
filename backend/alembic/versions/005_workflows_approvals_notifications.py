"""workflows_approvals_notifications

Revision ID: 005_workflows_approvals
Revises: 004_document_intelligence
Create Date: 2026-11-25 12:10:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "005_workflows_approvals"
down_revision: str | Sequence[str] | None = "004_document_intelligence"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_TABLES = (
    "notifications",
    "workflow_definitions",
    "workflow_instances",
    "approval_history_events",
    "workflow_task_executions",
)


def upgrade() -> None:
    bind = op.get_bind()

    op.create_table(
        "notifications",
        sa.Column("recipient_user_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(length=80), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("resource_type", sa.String(length=80), nullable=True),
        sa.Column("resource_id", sa.String(length=128), nullable=True),
        sa.Column("is_read", sa.Boolean(), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["recipient_user_id"], ["user_profiles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_notifications_created_at", "notifications", ["created_at"])
    op.create_index("ix_notifications_event_type", "notifications", ["event_type"])
    op.create_index("ix_notifications_is_read", "notifications", ["is_read"])
    op.create_index("ix_notifications_organization_id", "notifications", ["organization_id"])
    op.create_index("ix_notifications_recipient_user_id", "notifications", ["recipient_user_id"])

    op.create_table(
        "workflow_definitions",
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("resource_type", sa.String(length=80), nullable=False),
        sa.Column("require_reviewer", sa.Boolean(), nullable=False),
        sa.Column("require_checker", sa.Boolean(), nullable=False),
        sa.Column("allow_self_approval", sa.Boolean(), nullable=False),
        sa.Column("amount_threshold_for_checker", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("tasks_template", sa.JSON(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "code", name="uq_workflow_def_org_code"),
    )
    op.create_index("ix_workflow_definitions_code", "workflow_definitions", ["code"])
    op.create_index(
        "ix_workflow_definitions_organization_id", "workflow_definitions", ["organization_id"]
    )
    op.create_index(
        "ix_workflow_definitions_resource_type", "workflow_definitions", ["resource_type"]
    )

    op.create_table(
        "workflow_instances",
        sa.Column("definition_id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=True),
        sa.Column("resource_type", sa.String(length=80), nullable=False),
        sa.Column("resource_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "DRAFT",
                "SUBMITTED",
                "REVIEWER_APPROVAL",
                "CHECKER_APPROVAL",
                "APPROVED",
                "EXECUTION",
                "COMPLETED",
                "REJECTED",
                "FAILED",
                "CANCELLED",
                "REQUIRES_CORRECTION",
                name="workflow_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("required_stages", sa.JSON(), nullable=False),
        sa.Column("completed_stages", sa.JSON(), nullable=False),
        sa.Column("submitted_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("assigned_reviewer_id", sa.Uuid(), nullable=True),
        sa.Column("assigned_checker_id", sa.Uuid(), nullable=True),
        sa.Column("approval_request_id", sa.Uuid(), nullable=True),
        sa.Column("submission_count", sa.Integer(), nullable=False),
        sa.Column("rejection_reason", sa.Text(), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("execution_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["approval_request_id"], ["approval_requests.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["assigned_checker_id"], ["user_profiles.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["assigned_reviewer_id"], ["user_profiles.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["definition_id"], ["workflow_definitions.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["submitted_by_user_id"], ["user_profiles.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_workflow_instances_approval_request_id",
        "workflow_instances",
        ["approval_request_id"],
    )
    op.create_index(
        "ix_workflow_instances_assigned_checker_id", "workflow_instances", ["assigned_checker_id"]
    )
    op.create_index(
        "ix_workflow_instances_assigned_reviewer_id",
        "workflow_instances",
        ["assigned_reviewer_id"],
    )
    op.create_index("ix_workflow_instances_company_id", "workflow_instances", ["company_id"])
    op.create_index("ix_workflow_instances_definition_id", "workflow_instances", ["definition_id"])
    op.create_index(
        "ix_workflow_instances_idempotency_key", "workflow_instances", ["idempotency_key"]
    )
    op.create_index(
        "ix_workflow_instances_organization_id", "workflow_instances", ["organization_id"]
    )
    op.create_index("ix_workflow_instances_resource_id", "workflow_instances", ["resource_id"])
    op.create_index("ix_workflow_instances_resource_type", "workflow_instances", ["resource_type"])
    op.create_index("ix_workflow_instances_scheduled_at", "workflow_instances", ["scheduled_at"])
    op.create_index("ix_workflow_instances_status", "workflow_instances", ["status"])
    op.create_index(
        "ix_workflow_instances_submitted_by_user_id",
        "workflow_instances",
        ["submitted_by_user_id"],
    )

    op.create_table(
        "approval_history_events",
        sa.Column("workflow_instance_id", sa.Uuid(), nullable=False),
        sa.Column("stage_name", sa.String(length=64), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("from_status", sa.String(length=64), nullable=True),
        sa.Column("to_status", sa.String(length=64), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("actor_role", sa.String(length=64), nullable=True),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("metadata_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["actor_user_id"], ["user_profiles.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["workflow_instance_id"], ["workflow_instances.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_approval_history_events_action", "approval_history_events", ["action"])
    op.create_index(
        "ix_approval_history_events_actor_user_id", "approval_history_events", ["actor_user_id"]
    )
    op.create_index(
        "ix_approval_history_events_created_at", "approval_history_events", ["created_at"]
    )
    op.create_index(
        "ix_approval_history_events_organization_id",
        "approval_history_events",
        ["organization_id"],
    )
    op.create_index(
        "ix_approval_history_events_workflow_instance_id",
        "approval_history_events",
        ["workflow_instance_id"],
    )

    op.create_table(
        "workflow_task_executions",
        sa.Column("workflow_instance_id", sa.Uuid(), nullable=False),
        sa.Column("task_key", sa.String(length=80), nullable=False),
        sa.Column("task_name", sa.String(length=200), nullable=False),
        sa.Column("task_type", sa.String(length=64), nullable=False),
        sa.Column("sequence_order", sa.Integer(), nullable=False),
        sa.Column("condition_expr", sa.JSON(), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "PENDING",
                "SKIPPED",
                "RUNNING",
                "SUCCEEDED",
                "FAILED",
                "TIMED_OUT",
                "INTERRUPTED",
                name="workflow_task_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("max_retries", sa.Integer(), nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("input_payload", sa.JSON(), nullable=False),
        sa.Column("output_payload", sa.JSON(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["workflow_instance_id"], ["workflow_instances.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "workflow_instance_id", "task_key", name="uq_workflow_task_instance_key"
        ),
    )
    op.create_index(
        "ix_workflow_task_executions_organization_id",
        "workflow_task_executions",
        ["organization_id"],
    )
    op.create_index("ix_workflow_task_executions_status", "workflow_task_executions", ["status"])
    op.create_index(
        "ix_workflow_task_executions_workflow_instance_id",
        "workflow_task_executions",
        ["workflow_instance_id"],
    )

    if bind.dialect.name == "postgresql":
        for table_name in TENANT_TABLES:
            op.execute(f"ALTER TABLE {table_name} ENABLE ROW LEVEL SECURITY;")
            op.execute(f"ALTER TABLE {table_name} FORCE ROW LEVEL SECURITY;")
            op.execute(
                f"""
                CREATE POLICY {table_name}_tenant_isolation ON {table_name}
                    USING (organization_id = app_current_organization_id())
                    WITH CHECK (organization_id = app_current_organization_id());
                """
            )
        op.execute(
            """
            CREATE OR REPLACE FUNCTION prevent_approval_history_mutation()
            RETURNS TRIGGER AS $$
            BEGIN
                RAISE EXCEPTION 'approval_history_events is immutable and append-only';
            END;
            $$ LANGUAGE plpgsql;
            """
        )
        op.execute(
            """
            CREATE TRIGGER trg_approval_history_immutable
                BEFORE UPDATE OR DELETE ON approval_history_events
                FOR EACH ROW EXECUTE FUNCTION prevent_approval_history_mutation();
            """
        )
    elif bind.dialect.name == "sqlite":
        op.execute(
            """
            CREATE TRIGGER trg_approval_history_no_update
                BEFORE UPDATE ON approval_history_events
            BEGIN
                SELECT RAISE(ABORT, 'approval_history_events is immutable');
            END;
            """
        )
        op.execute(
            """
            CREATE TRIGGER trg_approval_history_no_delete
                BEFORE DELETE ON approval_history_events
            BEGIN
                SELECT RAISE(ABORT, 'approval_history_events is immutable');
            END;
            """
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            "DROP TRIGGER IF EXISTS trg_approval_history_immutable ON approval_history_events;"
        )
        op.execute("DROP FUNCTION IF EXISTS prevent_approval_history_mutation();")
        for table_name in TENANT_TABLES:
            op.execute(f"DROP POLICY IF EXISTS {table_name}_tenant_isolation ON {table_name};")
            op.execute(f"ALTER TABLE {table_name} DISABLE ROW LEVEL SECURITY;")
    elif bind.dialect.name == "sqlite":
        op.execute("DROP TRIGGER IF EXISTS trg_approval_history_no_update;")
        op.execute("DROP TRIGGER IF EXISTS trg_approval_history_no_delete;")

    op.drop_table("workflow_task_executions")
    op.drop_table("approval_history_events")
    op.drop_table("workflow_instances")
    op.drop_table("workflow_definitions")
    op.drop_table("notifications")
