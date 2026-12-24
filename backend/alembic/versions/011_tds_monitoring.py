"""tds_monitoring

Revision ID: 011_tds_monitoring
Revises: 010_work_orders
Create Date: 2026-11-25 16:20:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "011_tds_monitoring"
down_revision: str | Sequence[str] | None = "010_work_orders"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TDS_TABLES = (
    "tds_rules",
    "tds_monthly_summaries",
    "tds_invoice_entries",
    "tds_payment_reminders",
)


def upgrade() -> None:
    bind = op.get_bind()

    op.create_table(
        "tds_rules",
        sa.Column("rule_code", sa.String(length=64), nullable=False),
        sa.Column("section_code", sa.String(length=16), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column("rate_percent", sa.Numeric(precision=8, scale=4), nullable=False),
        sa.Column("higher_rate_no_pan_percent", sa.Numeric(precision=8, scale=4), nullable=True),
        sa.Column(
            "single_transaction_threshold", sa.Numeric(precision=18, scale=4), nullable=False
        ),
        sa.Column("annual_cumulative_threshold", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("due_day_of_next_month", sa.Integer(), nullable=False),
        sa.Column("march_due_day", sa.Integer(), nullable=False),
        sa.Column("conditions", sa.JSON(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("superseded_by_rule_id", sa.Uuid(), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["user_profiles.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["superseded_by_rule_id"], ["tds_rules.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "rule_code", "version", name="uq_tds_rule_org_code_ver"),
    )
    op.create_index("ix_tds_rules_effective_from", "tds_rules", ["effective_from"])
    op.create_index("ix_tds_rules_effective_to", "tds_rules", ["effective_to"])
    op.create_index("ix_tds_rules_is_active", "tds_rules", ["is_active"])
    op.create_index("ix_tds_rules_organization_id", "tds_rules", ["organization_id"])
    op.create_index("ix_tds_rules_rule_code", "tds_rules", ["rule_code"])
    op.create_index("ix_tds_rules_section_code", "tds_rules", ["section_code"])

    op.create_table(
        "tds_monthly_summaries",
        sa.Column("company_id", sa.Uuid(), nullable=True),
        sa.Column("financial_year", sa.String(length=16), nullable=False),
        sa.Column("period_month", sa.String(length=7), nullable=False),
        sa.Column("payment_due_date", sa.Date(), nullable=False),
        sa.Column("total_invoices_scanned", sa.Integer(), nullable=False),
        sa.Column("invoices_with_tds", sa.Integer(), nullable=False),
        sa.Column("invoices_missing_tds", sa.Integer(), nullable=False),
        sa.Column("duplicate_invoices_count", sa.Integer(), nullable=False),
        sa.Column("total_taxable_base", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("total_computed_tds", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("total_tally_deducted_tds", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("total_shortfall_tds", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("total_paid_tds", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("section_breakdown", sa.JSON(), nullable=False),
        sa.Column(
            "verification_status",
            sa.Enum(
                "pending_verification",
                "verified",
                "rejected",
                name="tds_verification_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("verified_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verification_notes", sa.Text(), nullable=True),
        sa.Column(
            "payment_status",
            sa.Enum(
                "unpaid",
                "partially_paid",
                "payment_recorded_tally",
                "paid",
                "overdue",
                name="tds_payment_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("payment_recorded_in_tally", sa.Boolean(), nullable=False),
        sa.Column("matched_tally_payment_voucher_id", sa.Uuid(), nullable=True),
        sa.Column("challan_number", sa.String(length=64), nullable=True),
        sa.Column("bsr_code", sa.String(length=32), nullable=True),
        sa.Column("payment_date", sa.Date(), nullable=True),
        sa.Column("paid_confirmed_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("paid_confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["matched_tally_payment_voucher_id"], ["tally_vouchers.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["paid_confirmed_by_user_id"], ["user_profiles.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["verified_by_user_id"], ["user_profiles.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "period_month", name="uq_tds_monthly_org_period"),
    )
    op.create_index("ix_tds_monthly_summaries_company_id", "tds_monthly_summaries", ["company_id"])
    op.create_index(
        "ix_tds_monthly_summaries_financial_year", "tds_monthly_summaries", ["financial_year"]
    )
    op.create_index(
        "ix_tds_monthly_summaries_matched_tally_payment_voucher_id",
        "tds_monthly_summaries",
        ["matched_tally_payment_voucher_id"],
    )
    op.create_index(
        "ix_tds_monthly_summaries_organization_id", "tds_monthly_summaries", ["organization_id"]
    )
    op.create_index(
        "ix_tds_monthly_summaries_payment_due_date", "tds_monthly_summaries", ["payment_due_date"]
    )
    op.create_index(
        "ix_tds_monthly_summaries_payment_status", "tds_monthly_summaries", ["payment_status"]
    )
    op.create_index(
        "ix_tds_monthly_summaries_period_month", "tds_monthly_summaries", ["period_month"]
    )
    op.create_index(
        "ix_tds_monthly_summaries_verification_status",
        "tds_monthly_summaries",
        ["verification_status"],
    )

    op.create_table(
        "tds_invoice_entries",
        sa.Column("monthly_summary_id", sa.Uuid(), nullable=True),
        sa.Column("tally_connection_id", sa.Uuid(), nullable=True),
        sa.Column("tally_voucher_id", sa.Uuid(), nullable=False),
        sa.Column("tds_rule_id", sa.Uuid(), nullable=True),
        sa.Column("invoice_number", sa.String(length=128), nullable=False),
        sa.Column("invoice_date", sa.Date(), nullable=False),
        sa.Column("period_month", sa.String(length=7), nullable=False),
        sa.Column("financial_year", sa.String(length=16), nullable=False),
        sa.Column("party_name", sa.String(length=255), nullable=False),
        sa.Column("party_pan", sa.String(length=16), nullable=True),
        sa.Column("payee_type", sa.String(length=32), nullable=False),
        sa.Column("expense_ledger_name", sa.String(length=255), nullable=True),
        sa.Column("matched_section_code", sa.String(length=16), nullable=True),
        sa.Column("matched_rule_code", sa.String(length=64), nullable=True),
        sa.Column("matched_rule_version", sa.Integer(), nullable=True),
        sa.Column("gross_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("gst_excluded_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("taxable_base_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("applicable_rate_percent", sa.Numeric(precision=8, scale=4), nullable=False),
        sa.Column("threshold_reason", sa.String(length=128), nullable=True),
        sa.Column("computed_tds_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("tally_deducted_tds_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("tally_tds_ledger_name", sa.String(length=255), nullable=True),
        sa.Column("variance_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column(
            "deduction_status",
            sa.Enum(
                "deducted",
                "missing_tds",
                "short_deducted",
                "excess_deducted",
                "not_applicable",
                "duplicate",
                name="tds_deduction_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("is_duplicate", sa.Boolean(), nullable=False),
        sa.Column("duplicate_of_entry_id", sa.Uuid(), nullable=True),
        sa.Column("duplicate_reason", sa.String(length=255), nullable=True),
        sa.Column("payment_due_date", sa.Date(), nullable=False),
        sa.Column(
            "verification_status",
            sa.Enum(
                "pending_verification",
                "verified",
                "rejected",
                name="tds_verification_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("verified_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verification_notes", sa.Text(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["duplicate_of_entry_id"], ["tds_invoice_entries.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["monthly_summary_id"], ["tds_monthly_summaries.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["tally_connection_id"], ["tally_connections.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["tally_voucher_id"], ["tally_vouchers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tds_rule_id"], ["tds_rules.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["verified_by_user_id"], ["user_profiles.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "tally_voucher_id", name="uq_tds_invoice_org_voucher"),
    )
    op.create_index(
        "ix_tds_invoice_entries_deduction_status", "tds_invoice_entries", ["deduction_status"]
    )
    op.create_index(
        "ix_tds_invoice_entries_financial_year", "tds_invoice_entries", ["financial_year"]
    )
    op.create_index("ix_tds_invoice_entries_invoice_date", "tds_invoice_entries", ["invoice_date"])
    op.create_index(
        "ix_tds_invoice_entries_invoice_number", "tds_invoice_entries", ["invoice_number"]
    )
    op.create_index("ix_tds_invoice_entries_is_duplicate", "tds_invoice_entries", ["is_duplicate"])
    op.create_index(
        "ix_tds_invoice_entries_matched_section_code",
        "tds_invoice_entries",
        ["matched_section_code"],
    )
    op.create_index(
        "ix_tds_invoice_entries_monthly_summary_id",
        "tds_invoice_entries",
        ["monthly_summary_id"],
    )
    op.create_index(
        "ix_tds_invoice_entries_organization_id", "tds_invoice_entries", ["organization_id"]
    )
    op.create_index("ix_tds_invoice_entries_party_name", "tds_invoice_entries", ["party_name"])
    op.create_index(
        "ix_tds_invoice_entries_payment_due_date", "tds_invoice_entries", ["payment_due_date"]
    )
    op.create_index("ix_tds_invoice_entries_period_month", "tds_invoice_entries", ["period_month"])
    op.create_index(
        "ix_tds_invoice_entries_tally_connection_id",
        "tds_invoice_entries",
        ["tally_connection_id"],
    )
    op.create_index(
        "ix_tds_invoice_entries_tally_voucher_id", "tds_invoice_entries", ["tally_voucher_id"]
    )
    op.create_index("ix_tds_invoice_entries_tds_rule_id", "tds_invoice_entries", ["tds_rule_id"])
    op.create_index(
        "ix_tds_invoice_entries_verification_status",
        "tds_invoice_entries",
        ["verification_status"],
    )

    op.create_table(
        "tds_payment_reminders",
        sa.Column("monthly_summary_id", sa.Uuid(), nullable=False),
        sa.Column(
            "channel",
            sa.Enum(
                "email",
                "whatsapp_business",
                name="ingestion_channel_type",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("recipient", sa.String(length=320), nullable=False),
        sa.Column("reminder_kind", sa.String(length=32), nullable=False),
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=False),
        sa.Column("dedup_key", sa.String(length=160), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "scheduled",
                "sent",
                "cancelled_paid",
                "cancelled_manual",
                name="tds_reminder_status",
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
        sa.ForeignKeyConstraint(
            ["monthly_summary_id"], ["tds_monthly_summaries.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "dedup_key", name="uq_tds_reminder_org_dedup"),
    )
    op.create_index("ix_tds_payment_reminders_channel", "tds_payment_reminders", ["channel"])
    op.create_index(
        "ix_tds_payment_reminders_monthly_summary_id",
        "tds_payment_reminders",
        ["monthly_summary_id"],
    )
    op.create_index(
        "ix_tds_payment_reminders_organization_id", "tds_payment_reminders", ["organization_id"]
    )
    op.create_index(
        "ix_tds_payment_reminders_scheduled_for", "tds_payment_reminders", ["scheduled_for"]
    )
    op.create_index("ix_tds_payment_reminders_status", "tds_payment_reminders", ["status"])

    if bind.dialect.name == "postgresql":
        for tbl in TDS_TABLES:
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
        for tbl in TDS_TABLES:
            op.execute(f"DROP POLICY IF EXISTS {tbl}_tenant_isolation ON {tbl};")
            op.execute(f"ALTER TABLE {tbl} NO FORCE ROW LEVEL SECURITY;")
            op.execute(f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY;")

    op.drop_table("tds_payment_reminders")
    op.drop_table("tds_invoice_entries")
    op.drop_table("tds_monthly_summaries")
    op.drop_table("tds_rules")
