"""email_mailbox_sync

Revision ID: 014_email_mailbox_sync
Revises: 013_payroll_automation
Create Date: 2026-12-02 15:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "014_email_mailbox_sync"
down_revision: str | Sequence[str] | None = "013_payroll_automation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EMAIL_TABLES = ("email_mailbox_configs",)


def upgrade() -> None:
    bind = op.get_bind()

    op.create_table(
        "email_mailbox_configs",
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column("auto_poll_enabled", sa.Boolean(), nullable=False),
        sa.Column("imap_host", sa.String(length=255), nullable=False),
        sa.Column("imap_port", sa.Integer(), nullable=False),
        sa.Column("email_address", sa.String(length=320), nullable=False),
        sa.Column("encrypted_app_password", sa.Text(), nullable=True),
        sa.Column("mailbox_folder", sa.String(length=128), nullable=False),
        sa.Column("allowed_senders", sa.JSON(), nullable=False),
        sa.Column("subject_filter", sa.String(length=200), nullable=True),
        sa.Column("mark_as_read", sa.Boolean(), nullable=False),
        sa.Column("default_company_id", sa.Uuid(), nullable=True),
        sa.Column("default_tally_connection_id", sa.Uuid(), nullable=True),
        sa.Column("configured_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("last_synced_uid", sa.Integer(), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_sync_status", sa.String(length=32), nullable=True),
        sa.Column("last_sync_error", sa.Text(), nullable=True),
        sa.Column("last_sync_count", sa.Integer(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["configured_by_user_id"], ["user_profiles.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["default_company_id"], ["companies.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["default_tally_connection_id"], ["tally_connections.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", name="uq_email_mailbox_org"),
    )
    op.create_index(
        "ix_email_mailbox_configs_organization_id",
        "email_mailbox_configs",
        ["organization_id"],
    )

    if bind.dialect.name == "postgresql":
        for tbl in EMAIL_TABLES:
            op.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY;")
            op.execute(f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY;")
            op.execute(
                f"""
                CREATE POLICY {tbl}_tenant_isolation ON {tbl}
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
        for tbl in EMAIL_TABLES:
            op.execute(f"DROP POLICY IF EXISTS {tbl}_tenant_isolation ON {tbl};")
            op.execute(f"ALTER TABLE {tbl} NO FORCE ROW LEVEL SECURITY;")
            op.execute(f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY;")

    op.drop_table("email_mailbox_configs")
