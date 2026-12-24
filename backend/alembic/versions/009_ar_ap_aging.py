"""ar_ap_aging

Revision ID: 009_ar_ap_aging
Revises: 008_bank_recon
Create Date: 2026-11-25 15:55:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "009_ar_ap_aging"
down_revision: str | Sequence[str] | None = "008_bank_recon"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

AGING_TABLES = (
    "aging_invoices",
    "aging_payments",
    "payment_reminder_schedules",
)


def upgrade() -> None:
    bind = op.get_bind()

    op.create_table(
        "aging_invoices",
        sa.Column("tally_connection_id", sa.Uuid(), nullable=True),
        sa.Column("tally_voucher_id", sa.Uuid(), nullable=True),
        sa.Column(
            "side",
            sa.Enum("RECEIVABLE", "PAYABLE", name="aging_side", native_enum=False),
            nullable=False,
        ),
        sa.Column("party_name", sa.String(length=255), nullable=False),
        sa.Column("invoice_number", sa.String(length=128), nullable=False),
        sa.Column("invoice_date", sa.Date(), nullable=False),
        sa.Column("payment_terms_text", sa.String(length=64), nullable=False),
        sa.Column("payment_terms_days", sa.Integer(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("original_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("paid_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("outstanding_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("source_narration", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["tally_connection_id"], ["tally_connections.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["tally_voucher_id"], ["tally_vouchers.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id",
            "side",
            "invoice_number",
            "party_name",
            name="uq_aging_invoice_org_side_num_party",
        ),
    )
    op.create_index("ix_aging_invoices_due_date", "aging_invoices", ["due_date"])
    op.create_index("ix_aging_invoices_invoice_date", "aging_invoices", ["invoice_date"])
    op.create_index("ix_aging_invoices_invoice_number", "aging_invoices", ["invoice_number"])
    op.create_index("ix_aging_invoices_organization_id", "aging_invoices", ["organization_id"])
    op.create_index("ix_aging_invoices_party_name", "aging_invoices", ["party_name"])
    op.create_index("ix_aging_invoices_side", "aging_invoices", ["side"])
    op.create_index("ix_aging_invoices_status", "aging_invoices", ["status"])
    op.create_index(
        "ix_aging_invoices_tally_connection_id", "aging_invoices", ["tally_connection_id"]
    )
    op.create_index("ix_aging_invoices_tally_voucher_id", "aging_invoices", ["tally_voucher_id"])

    op.create_table(
        "aging_payments",
        sa.Column("tally_voucher_id", sa.Uuid(), nullable=True),
        sa.Column(
            "side",
            sa.Enum("RECEIVABLE", "PAYABLE", name="aging_side", native_enum=False),
            nullable=False,
        ),
        sa.Column("party_name", sa.String(length=255), nullable=False),
        sa.Column("voucher_reference", sa.String(length=128), nullable=False),
        sa.Column("payment_date", sa.Date(), nullable=False),
        sa.Column("amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("allocated_invoice_numbers", sa.JSON(), nullable=False),
        sa.Column("narration", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tally_voucher_id"], ["tally_vouchers.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id",
            "side",
            "voucher_reference",
            name="uq_aging_payment_org_side_ref",
        ),
    )
    op.create_index("ix_aging_payments_organization_id", "aging_payments", ["organization_id"])
    op.create_index("ix_aging_payments_party_name", "aging_payments", ["party_name"])
    op.create_index("ix_aging_payments_payment_date", "aging_payments", ["payment_date"])
    op.create_index("ix_aging_payments_side", "aging_payments", ["side"])
    op.create_index("ix_aging_payments_tally_voucher_id", "aging_payments", ["tally_voucher_id"])
    op.create_index("ix_aging_payments_voucher_reference", "aging_payments", ["voucher_reference"])

    op.create_table(
        "payment_reminder_schedules",
        sa.Column("aging_invoice_id", sa.Uuid(), nullable=False),
        sa.Column(
            "channel",
            sa.Enum(
                "UPLOAD",
                "EMAIL",
                "WHATSAPP_BUSINESS",
                name="ingestion_channel_type",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("recipient", sa.String(length=320), nullable=False),
        sa.Column("reminder_kind", sa.String(length=32), nullable=False),
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=False),
        sa.Column("dedup_key", sa.String(length=255), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "SCHEDULED",
                "SENT",
                "CANCELLED_PAID",
                "CANCELLED_MANUAL",
                name="reminder_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stopped_reason", sa.String(length=255), nullable=True),
        sa.Column("delivery_payload", sa.JSON(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["aging_invoice_id"], ["aging_invoices.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "dedup_key", name="uq_payment_reminder_org_dedup"),
    )
    op.create_index(
        "ix_payment_reminder_schedules_aging_invoice_id",
        "payment_reminder_schedules",
        ["aging_invoice_id"],
    )
    op.create_index(
        "ix_payment_reminder_schedules_channel", "payment_reminder_schedules", ["channel"]
    )
    op.create_index(
        "ix_payment_reminder_schedules_organization_id",
        "payment_reminder_schedules",
        ["organization_id"],
    )
    op.create_index(
        "ix_payment_reminder_schedules_scheduled_for",
        "payment_reminder_schedules",
        ["scheduled_for"],
    )
    op.create_index(
        "ix_payment_reminder_schedules_status", "payment_reminder_schedules", ["status"]
    )

    if bind.dialect.name == "postgresql":
        for tbl in AGING_TABLES:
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
        for tbl in AGING_TABLES:
            op.execute(f"DROP POLICY IF EXISTS {tbl}_tenant_isolation ON {tbl};")
            op.execute(f"ALTER TABLE {tbl} NO FORCE ROW LEVEL SECURITY;")
            op.execute(f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY;")

    op.drop_table("payment_reminder_schedules")
    op.drop_table("aging_payments")
    op.drop_table("aging_invoices")
