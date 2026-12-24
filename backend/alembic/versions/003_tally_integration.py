"""tally_integration

Revision ID: 003_tally_integration
Revises: 002_auth_rbac_rls
Create Date: 2026-11-25 11:35:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "003_tally_integration"
down_revision: str | Sequence[str] | None = "002_auth_rbac_rls"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TALLY_TABLES = (
    "tally_connections",
    "tally_masters",
    "tally_vouchers",
    "tally_sync_jobs",
    "tally_integration_logs",
)


def upgrade() -> None:
    bind = op.get_bind()

    op.create_table(
        "tally_connections",
        sa.Column("company_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("tally_company_name", sa.String(length=250), nullable=True),
        sa.Column("tally_company_guid", sa.String(length=128), nullable=True),
        sa.Column("tally_version", sa.String(length=64), nullable=True),
        sa.Column("agent_hostname", sa.String(length=200), nullable=True),
        sa.Column("agent_token_hash", sa.String(length=64), nullable=False),
        sa.Column("token_prefix", sa.String(length=16), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "REGISTERED",
                "ONLINE",
                "DEGRADED",
                "OFFLINE",
                "REVOKED",
                name="tally_connection_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_tally_connections_agent_token_hash",
        "tally_connections",
        ["agent_token_hash"],
        unique=True,
    )
    op.create_index(
        "ix_tally_connections_company_id", "tally_connections", ["company_id"], unique=False
    )
    op.create_index(
        "ix_tally_connections_organization_id",
        "tally_connections",
        ["organization_id"],
        unique=False,
    )
    op.create_index("ix_tally_connections_status", "tally_connections", ["status"], unique=False)

    op.create_table(
        "tally_masters",
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        sa.Column("master_type", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("parent_name", sa.String(length=255), nullable=True),
        sa.Column("guid", sa.String(length=128), nullable=True),
        sa.Column("gstin", sa.String(length=32), nullable=True),
        sa.Column("is_revenue", sa.Boolean(), nullable=True),
        sa.Column("opening_balance", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("raw_data", sa.JSON(), nullable=True),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["connection_id"], ["tally_connections.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "connection_id", "master_type", "name", name="uq_tally_master_conn_type_name"
        ),
    )
    op.create_index(
        "ix_tally_masters_connection_id", "tally_masters", ["connection_id"], unique=False
    )
    op.create_index(
        "ix_tally_masters_master_type", "tally_masters", ["master_type"], unique=False
    )
    op.create_index("ix_tally_masters_name", "tally_masters", ["name"], unique=False)
    op.create_index(
        "ix_tally_masters_organization_id", "tally_masters", ["organization_id"], unique=False
    )

    op.create_table(
        "tally_vouchers",
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=True),
        sa.Column("direction", sa.String(length=16), nullable=False),
        sa.Column(
            "voucher_type",
            sa.Enum(
                "SALES",
                "PURCHASE",
                "JOURNAL",
                "PAYMENT",
                "RECEIPT",
                "CREDIT_NOTE",
                "DEBIT_NOTE",
                name="tally_voucher_type",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("voucher_number", sa.String(length=64), nullable=True),
        sa.Column("external_reference", sa.String(length=128), nullable=False),
        sa.Column("voucher_date", sa.Date(), nullable=False),
        sa.Column("party_ledger_name", sa.String(length=255), nullable=True),
        sa.Column("narration", sa.Text(), nullable=True),
        sa.Column("total_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("gst_applicable", sa.Boolean(), nullable=False),
        sa.Column("party_gstin", sa.String(length=15), nullable=True),
        sa.Column("place_of_supply", sa.String(length=64), nullable=True),
        sa.Column("cgst_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("sgst_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("igst_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("entries", sa.JSON(), nullable=False),
        sa.Column("approval_request_id", sa.Uuid(), nullable=True),
        sa.Column(
            "posting_status",
            sa.Enum(
                "SYNCED",
                "DRAFT",
                "PENDING_APPROVAL",
                "APPROVED",
                "QUEUED",
                "POSTED",
                "FAILED",
                name="tally_voucher_posting_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("tally_guid", sa.String(length=128), nullable=True),
        sa.Column("tally_master_id", sa.String(length=64), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["approval_request_id"], ["approval_requests.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["connection_id"], ["tally_connections.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id",
            "connection_id",
            "direction",
            "external_reference",
            name="uq_tally_voucher_org_conn_dir_extref",
        ),
    )
    op.create_index(
        "ix_tally_vouchers_approval_request_id",
        "tally_vouchers",
        ["approval_request_id"],
        unique=False,
    )
    op.create_index(
        "ix_tally_vouchers_company_id", "tally_vouchers", ["company_id"], unique=False
    )
    op.create_index(
        "ix_tally_vouchers_connection_id", "tally_vouchers", ["connection_id"], unique=False
    )
    op.create_index("ix_tally_vouchers_direction", "tally_vouchers", ["direction"], unique=False)
    op.create_index(
        "ix_tally_vouchers_external_reference",
        "tally_vouchers",
        ["external_reference"],
        unique=False,
    )
    op.create_index(
        "ix_tally_vouchers_organization_id", "tally_vouchers", ["organization_id"], unique=False
    )
    op.create_index(
        "ix_tally_vouchers_posting_status", "tally_vouchers", ["posting_status"], unique=False
    )
    op.create_index(
        "ix_tally_vouchers_voucher_date", "tally_vouchers", ["voucher_date"], unique=False
    )
    op.create_index(
        "ix_tally_vouchers_voucher_type", "tally_vouchers", ["voucher_type"], unique=False
    )

    op.create_table(
        "tally_sync_jobs",
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        sa.Column(
            "operation",
            sa.Enum(
                "FETCH_COMPANY_INFO",
                "FETCH_CHART_OF_ACCOUNTS",
                "FETCH_LEDGERS",
                "FETCH_GROUPS",
                "FETCH_STOCK_ITEMS",
                "FETCH_SALES_VOUCHERS",
                "FETCH_PURCHASE_VOUCHERS",
                "FETCH_JOURNAL_VOUCHERS",
                "FETCH_PAYMENT_VOUCHERS",
                "FETCH_RECEIPT_VOUCHERS",
                "FETCH_OUTSTANDING_RECEIVABLES",
                "FETCH_OUTSTANDING_PAYABLES",
                "POST_SALES_VOUCHER",
                "POST_PURCHASE_VOUCHER",
                "POST_JOURNAL_VOUCHER",
                "POST_PAYMENT_VOUCHER",
                "POST_RECEIPT_VOUCHER",
                "POST_CREDIT_NOTE",
                "POST_DEBIT_NOTE",
                name="tally_command_type",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("direction", sa.String(length=16), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "QUEUED",
                "DISPATCHED",
                "SUCCEEDED",
                "FAILED",
                "DEAD_LETTER",
                name="tally_job_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("external_reference", sa.String(length=128), nullable=True),
        sa.Column("approval_request_id", sa.Uuid(), nullable=True),
        sa.Column("voucher_id", sa.Uuid(), nullable=True),
        sa.Column("request_payload", sa.JSON(), nullable=False),
        sa.Column("xml_payload", sa.Text(), nullable=False),
        sa.Column("result_payload", sa.JSON(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["approval_request_id"], ["approval_requests.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["connection_id"], ["tally_connections.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["user_profiles.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["voucher_id"], ["tally_vouchers.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_tally_sync_jobs_approval_request_id",
        "tally_sync_jobs",
        ["approval_request_id"],
        unique=False,
    )
    op.create_index(
        "ix_tally_sync_jobs_connection_id", "tally_sync_jobs", ["connection_id"], unique=False
    )
    op.create_index(
        "ix_tally_sync_jobs_external_reference",
        "tally_sync_jobs",
        ["external_reference"],
        unique=False,
    )
    op.create_index(
        "ix_tally_sync_jobs_idempotency_key", "tally_sync_jobs", ["idempotency_key"], unique=False
    )
    op.create_index(
        "ix_tally_sync_jobs_operation", "tally_sync_jobs", ["operation"], unique=False
    )
    op.create_index(
        "ix_tally_sync_jobs_organization_id", "tally_sync_jobs", ["organization_id"], unique=False
    )
    op.create_index("ix_tally_sync_jobs_status", "tally_sync_jobs", ["status"], unique=False)
    op.create_index(
        "ix_tally_sync_jobs_voucher_id", "tally_sync_jobs", ["voucher_id"], unique=False
    )

    op.create_table(
        "tally_integration_logs",
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=True),
        sa.Column("level", sa.String(length=16), nullable=False),
        sa.Column("event_type", sa.String(length=80), nullable=False),
        sa.Column("operation", sa.String(length=80), nullable=True),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("details", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["connection_id"], ["tally_connections.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["job_id"], ["tally_sync_jobs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_tally_integration_logs_connection_id",
        "tally_integration_logs",
        ["connection_id"],
        unique=False,
    )
    op.create_index(
        "ix_tally_integration_logs_created_at",
        "tally_integration_logs",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "ix_tally_integration_logs_event_type",
        "tally_integration_logs",
        ["event_type"],
        unique=False,
    )
    op.create_index(
        "ix_tally_integration_logs_job_id", "tally_integration_logs", ["job_id"], unique=False
    )
    op.create_index(
        "ix_tally_integration_logs_level", "tally_integration_logs", ["level"], unique=False
    )
    op.create_index(
        "ix_tally_integration_logs_organization_id",
        "tally_integration_logs",
        ["organization_id"],
        unique=False,
    )

    if bind.dialect.name == "postgresql":
        for table_name in TALLY_TABLES:
            op.execute(f"ALTER TABLE {table_name} ENABLE ROW LEVEL SECURITY;")
            op.execute(f"ALTER TABLE {table_name} FORCE ROW LEVEL SECURITY;")
            op.execute(
                f"""
                CREATE POLICY {table_name}_tenant_isolation ON {table_name}
                    USING (organization_id = app_current_organization_id())
                    WITH CHECK (organization_id = app_current_organization_id());
                """
            )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for table_name in TALLY_TABLES:
            op.execute(f"DROP POLICY IF EXISTS {table_name}_tenant_isolation ON {table_name};")
            op.execute(f"ALTER TABLE {table_name} DISABLE ROW LEVEL SECURITY;")

    op.drop_table("tally_integration_logs")
    op.drop_table("tally_sync_jobs")
    op.drop_table("tally_vouchers")
    op.drop_table("tally_masters")
    op.drop_table("tally_connections")
