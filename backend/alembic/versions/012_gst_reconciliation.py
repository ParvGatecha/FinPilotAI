"""gst_reconciliation

Revision ID: 012_gst_reconciliation
Revises: 011_tds_monitoring
Create Date: 2026-11-25 16:55:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "012_gst_reconciliation"
down_revision: str | Sequence[str] | None = "011_tds_monitoring"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GST_TABLES = (
    "gst_rules",
    "gst_return_records",
    "gst_recon_runs",
    "gst_recon_items",
    "gst_notices",
)


def upgrade() -> None:
    bind = op.get_bind()

    op.create_table(
        "gst_rules",
        sa.Column("rule_code", sa.String(length=64), nullable=False),
        sa.Column("rule_category", sa.String(length=48), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column("parameters", sa.JSON(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("superseded_by_rule_id", sa.Uuid(), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["user_profiles.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["superseded_by_rule_id"], ["gst_rules.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "rule_code", "version", name="uq_gst_rule_org_code_ver"),
    )
    op.create_index("ix_gst_rules_effective_from", "gst_rules", ["effective_from"])
    op.create_index("ix_gst_rules_effective_to", "gst_rules", ["effective_to"])
    op.create_index("ix_gst_rules_is_active", "gst_rules", ["is_active"])
    op.create_index("ix_gst_rules_organization_id", "gst_rules", ["organization_id"])
    op.create_index("ix_gst_rules_rule_category", "gst_rules", ["rule_category"])
    op.create_index("ix_gst_rules_rule_code", "gst_rules", ["rule_code"])

    op.create_table(
        "gst_return_records",
        sa.Column("company_id", sa.Uuid(), nullable=True),
        sa.Column("tally_voucher_id", sa.Uuid(), nullable=True),
        sa.Column(
            "source_type",
            sa.Enum(
                "tally_purchase",
                "tally_sales",
                "gstr1",
                "gstr2b",
                "gstr3b",
                "eway_bill",
                name="gst_dataset_source",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column(
            "doc_kind",
            sa.Enum(
                "invoice",
                "credit_note",
                "debit_note",
                "return_summary",
                "eway_bill",
                name="gst_document_kind",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("ingestion_method", sa.String(length=32), nullable=False),
        sa.Column("return_period", sa.String(length=7), nullable=False),
        sa.Column("external_key", sa.String(length=200), nullable=False),
        sa.Column("invoice_number", sa.String(length=128), nullable=False),
        sa.Column("normalized_invoice_number", sa.String(length=128), nullable=False),
        sa.Column("invoice_date", sa.Date(), nullable=False),
        sa.Column("party_name", sa.String(length=255), nullable=False),
        sa.Column("party_gstin", sa.String(length=20), nullable=True),
        sa.Column("own_gstin", sa.String(length=20), nullable=True),
        sa.Column("place_of_supply", sa.String(length=64), nullable=True),
        sa.Column("supply_type", sa.String(length=24), nullable=False),
        sa.Column("tax_classification", sa.String(length=24), nullable=False),
        sa.Column("taxable_value", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("igst_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("cgst_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("sgst_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("cess_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("total_tax_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("invoice_total", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("hsn_code", sa.String(length=16), nullable=True),
        sa.Column("ewb_number", sa.String(length=64), nullable=True),
        sa.Column("ewb_status", sa.String(length=24), nullable=True),
        sa.Column("is_rcm", sa.Boolean(), nullable=False),
        sa.Column("itc_available_flag", sa.String(length=8), nullable=True),
        sa.Column("supplier_filed", sa.Boolean(), nullable=False),
        sa.Column("is_goods_supply", sa.Boolean(), nullable=False),
        sa.Column("payment_days_elapsed", sa.Integer(), nullable=False),
        sa.Column("expense_category", sa.String(length=255), nullable=True),
        sa.Column("raw_payload", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tally_voucher_id"], ["tally_vouchers.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    for col in (
        "company_id",
        "doc_kind",
        "ewb_number",
        "external_key",
        "invoice_date",
        "invoice_number",
        "normalized_invoice_number",
        "organization_id",
        "party_gstin",
        "return_period",
        "source_type",
        "tally_voucher_id",
    ):
        op.create_index(f"ix_gst_return_records_{col}", "gst_return_records", [col])

    op.create_table(
        "gst_recon_runs",
        sa.Column("company_id", sa.Uuid(), nullable=True),
        sa.Column("return_period", sa.String(length=7), nullable=False),
        sa.Column("as_of_date", sa.Date(), nullable=False),
        sa.Column("executed_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("total_items_checked", sa.Integer(), nullable=False),
        sa.Column("matched_count", sa.Integer(), nullable=False),
        sa.Column("exception_count", sa.Integer(), nullable=False),
        sa.Column("match_accuracy_percent", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("total_itc_claimed_books", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("total_itc_eligible", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("total_itc_ineligible", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column(
            "total_itc_reversal_required", sa.Numeric(precision=18, scale=4), nullable=False
        ),
        sa.Column("total_tax_variance", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("summary_metrics", sa.JSON(), nullable=False),
        sa.Column("rule_versions_used", sa.JSON(), nullable=False),
        sa.Column(
            "review_status",
            sa.Enum(
                "pending_review",
                "approved",
                "rejected",
                name="gst_review_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("reviewed_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_notes", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["executed_by_user_id"], ["user_profiles.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["reviewed_by_user_id"], ["user_profiles.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    for col in ("company_id", "organization_id", "return_period", "review_status"):
        op.create_index(f"ix_gst_recon_runs_{col}", "gst_recon_runs", [col])

    op.create_table(
        "gst_recon_items",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column(
            "check_category",
            sa.Enum(
                "purchase_vs_2b",
                "sales_vs_1",
                "gstr1_vs_3b",
                "gstr1_vs_ewb",
                "itc_eligibility",
                "notice_management",
                name="gst_check_category",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column(
            "discrepancy_type",
            sa.Enum(
                "matched",
                "missing_invoice",
                "duplicate_invoice",
                "gstin_mismatch",
                "taxable_value_diff",
                "tax_amount_diff",
                "tax_classification_mismatch",
                "unmatched_record",
                "timing_difference",
                "itc_blocked",
                "itc_reversal_required",
                "notice_variance",
                name="gst_discrepancy_type",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("discrepancy_flags", sa.JSON(), nullable=False),
        sa.Column("primary_record_id", sa.Uuid(), nullable=True),
        sa.Column("counterparty_record_id", sa.Uuid(), nullable=True),
        sa.Column("invoice_number", sa.String(length=128), nullable=False),
        sa.Column("invoice_date", sa.Date(), nullable=True),
        sa.Column("return_period", sa.String(length=7), nullable=False),
        sa.Column("counterparty_return_period", sa.String(length=7), nullable=True),
        sa.Column("is_timing_difference", sa.Boolean(), nullable=False),
        sa.Column("is_credit_note", sa.Boolean(), nullable=False),
        sa.Column("party_name", sa.String(length=255), nullable=True),
        sa.Column("book_gstin", sa.String(length=20), nullable=True),
        sa.Column("portal_gstin", sa.String(length=20), nullable=True),
        sa.Column("book_taxable_value", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("portal_taxable_value", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("taxable_variance", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("book_tax_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("portal_tax_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("tax_variance", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("book_tax_classification", sa.String(length=24), nullable=True),
        sa.Column("portal_tax_classification", sa.String(length=24), nullable=True),
        sa.Column(
            "itc_status",
            sa.Enum(
                "eligible",
                "ineligible_blocked",
                "deferred_not_in_2b",
                "reversal_required",
                "partial_eligible",
                "not_applicable",
                name="gst_itc_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("eligible_itc_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("ineligible_itc_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("itc_reversal_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("supporting_calculation", sa.JSON(), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column(
            "accountant_decision",
            sa.Enum(
                "pending_review",
                "approved",
                "rejected",
                name="gst_review_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("accountant_notes", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["counterparty_record_id"], ["gst_return_records.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["primary_record_id"], ["gst_return_records.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["run_id"], ["gst_recon_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    for col in (
        "check_category",
        "counterparty_record_id",
        "discrepancy_type",
        "invoice_number",
        "itc_status",
        "organization_id",
        "primary_record_id",
        "return_period",
        "run_id",
    ):
        op.create_index(f"ix_gst_recon_items_{col}", "gst_recon_items", [col])

    op.create_table(
        "gst_notices",
        sa.Column("source_document_id", sa.Uuid(), nullable=True),
        sa.Column("reconciliation_run_id", sa.Uuid(), nullable=True),
        sa.Column("uploaded_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("notice_number", sa.String(length=128), nullable=False),
        sa.Column("notice_type", sa.String(length=64), nullable=False),
        sa.Column("section_invoked", sa.String(length=128), nullable=True),
        sa.Column("gstin", sa.String(length=20), nullable=True),
        sa.Column("tax_period", sa.String(length=32), nullable=True),
        sa.Column("issue_date", sa.Date(), nullable=False),
        sa.Column("response_due_date", sa.Date(), nullable=False),
        sa.Column("demanded_tax_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("demanded_interest_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("demanded_penalty_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("extracted_details", sa.JSON(), nullable=False),
        sa.Column("discrepancy_summary", sa.JSON(), nullable=False),
        sa.Column("supporting_working_papers", sa.JSON(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "uploaded",
                "extracted",
                "working_prepared",
                "pending_review",
                "approved",
                "rejected",
                name="gst_notice_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("reviewed_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_notes", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["reconciliation_run_id"], ["gst_recon_runs.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["reviewed_by_user_id"], ["user_profiles.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["source_document_id"], ["documents.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["uploaded_by_user_id"], ["user_profiles.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    for col in (
        "gstin",
        "notice_number",
        "notice_type",
        "organization_id",
        "reconciliation_run_id",
        "response_due_date",
        "source_document_id",
        "status",
        "tax_period",
    ):
        op.create_index(f"ix_gst_notices_{col}", "gst_notices", [col])

    if bind.dialect.name == "postgresql":
        for tbl in GST_TABLES:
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
        for tbl in GST_TABLES:
            op.execute(f"DROP POLICY IF EXISTS {tbl}_tenant_isolation ON {tbl};")
            op.execute(f"ALTER TABLE {tbl} NO FORCE ROW LEVEL SECURITY;")
            op.execute(f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY;")

    op.drop_table("gst_notices")
    op.drop_table("gst_recon_items")
    op.drop_table("gst_recon_runs")
    op.drop_table("gst_return_records")
    op.drop_table("gst_rules")
