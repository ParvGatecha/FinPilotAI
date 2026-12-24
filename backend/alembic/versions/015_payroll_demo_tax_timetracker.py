"""payroll_demo_tax_timetracker

Revision ID: 015_payroll_demo_tax_timetracker
Revises: 014_email_mailbox_sync
Create Date: 2026-12-04 17:10:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "015_payroll_demo_tax_timetracker"
down_revision: str | Sequence[str] | None = "014_email_mailbox_sync"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()

    with op.batch_alter_table("payroll_employees") as batch_op:
        batch_op.add_column(
            sa.Column(
                "tax_rate_percent",
                sa.Numeric(precision=6, scale=3),
                nullable=False,
                server_default="0.000",
            )
        )
        batch_op.add_column(
            sa.Column(
                "work_mode",
                sa.String(length=16),
                nullable=False,
                server_default="hybrid",
            )
        )

    with op.batch_alter_table("payroll_salary_revisions") as batch_op:
        batch_op.add_column(
            sa.Column(
                "tax_rate_percent",
                sa.Numeric(precision=6, scale=3),
                nullable=False,
                server_default="0.000",
            )
        )
        batch_op.add_column(
            sa.Column(
                "work_mode",
                sa.String(length=16),
                nullable=False,
                server_default="hybrid",
            )
        )

    with op.batch_alter_table("payroll_attendance_records") as batch_op:
        batch_op.add_column(
            sa.Column(
                "work_mode",
                sa.String(length=16),
                nullable=False,
                server_default="wfo",
            )
        )

    op.create_table(
        "payroll_time_tracker_configs",
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column("api_base_url", sa.String(length=500), nullable=True),
        sa.Column("workspace_id", sa.String(length=128), nullable=True),
        sa.Column("encrypted_api_key", sa.Text(), nullable=True),
        sa.Column("webhook_secret_hash", sa.String(length=64), nullable=True),
        sa.Column("default_wfh_tag", sa.String(length=64), nullable=False),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_sync_count", sa.Integer(), nullable=False),
        sa.Column("last_sync_error", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", name="uq_payroll_tracker_org"),
    )
    op.create_index(
        "ix_payroll_time_tracker_configs_organization_id",
        "payroll_time_tracker_configs",
        ["organization_id"],
    )

    if bind.dialect.name == "postgresql":
        op.execute("ALTER TABLE payroll_time_tracker_configs ENABLE ROW LEVEL SECURITY;")
        op.execute("ALTER TABLE payroll_time_tracker_configs FORCE ROW LEVEL SECURITY;")
        op.execute(
            """
            CREATE POLICY payroll_time_tracker_configs_tenant_isolation
            ON payroll_time_tracker_configs
            USING (
                current_setting('app.current_organization_id', true) IS NOT NULL
                AND current_setting('app.current_organization_id', true) <> ''
                AND organization_id = current_setting('app.current_organization_id', true)::uuid
            );
            """
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            "DROP POLICY IF EXISTS payroll_time_tracker_configs_tenant_isolation "
            "ON payroll_time_tracker_configs;"
        )
        op.execute("ALTER TABLE payroll_time_tracker_configs NO FORCE ROW LEVEL SECURITY;")
        op.execute("ALTER TABLE payroll_time_tracker_configs DISABLE ROW LEVEL SECURITY;")

    op.drop_table("payroll_time_tracker_configs")
    with op.batch_alter_table("payroll_attendance_records") as batch_op:
        batch_op.drop_column("work_mode")
    with op.batch_alter_table("payroll_salary_revisions") as batch_op:
        batch_op.drop_column("work_mode")
        batch_op.drop_column("tax_rate_percent")
    with op.batch_alter_table("payroll_employees") as batch_op:
        batch_op.drop_column("work_mode")
        batch_op.drop_column("tax_rate_percent")
