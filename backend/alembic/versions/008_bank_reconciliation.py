"""bank_reconciliation

Revision ID: 008_bank_recon
Revises: 007_journal_excel
Create Date: 2026-11-25 13:05:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "008_bank_recon"
down_revision: str | Sequence[str] | None = "007_journal_excel"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RECON_TABLES = (
    "bank_statement_imports",
    "bank_statement_transactions",
    "accounting_reconciliation_entries",
    "reconciliation_matches",
    "reconciliation_match_bank_links",
    "reconciliation_match_entry_links",
)


def upgrade() -> None:
    bind = op.get_bind()

    op.create_table(
        "bank_statement_imports",
        sa.Column("company_id", sa.Uuid(), nullable=True),
        sa.Column("tally_connection_id", sa.Uuid(), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("bank_ledger_name", sa.String(length=255), nullable=True),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("file_format", sa.String(length=16), nullable=False),
        sa.Column("file_size_bytes", sa.Integer(), nullable=False),
        sa.Column("file_sha256", sa.String(length=64), nullable=False),
        sa.Column("total_transactions", sa.Integer(), nullable=False),
        sa.Column("matched_transactions", sa.Integer(), nullable=False),
        sa.Column("unmatched_transactions", sa.Integer(), nullable=False),
        sa.Column("duplicate_transactions", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "UPLOADED",
                "MATCHED",
                "IN_REVIEW",
                "COMPLETED",
                name="reconciliation_run_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("summary_metrics", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["user_profiles.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["tally_connection_id"], ["tally_connections.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_bank_statement_imports_company_id", "bank_statement_imports", ["company_id"])
    op.create_index("ix_bank_statement_imports_file_sha256", "bank_statement_imports", ["file_sha256"])
    op.create_index(
        "ix_bank_statement_imports_organization_id", "bank_statement_imports", ["organization_id"]
    )
    op.create_index("ix_bank_statement_imports_status", "bank_statement_imports", ["status"])
    op.create_index(
        "ix_bank_statement_imports_tally_connection_id",
        "bank_statement_imports",
        ["tally_connection_id"],
    )

    op.create_table(
        "bank_statement_transactions",
        sa.Column("statement_id", sa.Uuid(), nullable=False),
        sa.Column("row_number", sa.Integer(), nullable=False),
        sa.Column("txn_date", sa.Date(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("reference_number", sa.String(length=128), nullable=True),
        sa.Column("utr_number", sa.String(length=128), nullable=True),
        sa.Column("invoice_reference", sa.String(length=128), nullable=True),
        sa.Column("extracted_party_name", sa.String(length=255), nullable=True),
        sa.Column(
            "direction",
            sa.Enum("CREDIT", "DEBIT", name="bank_statement_direction", native_enum=False),
            nullable=False,
        ),
        sa.Column("amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("running_balance", sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column("raw_row", sa.JSON(), nullable=False),
        sa.Column("is_duplicate", sa.Boolean(), nullable=False),
        sa.Column("duplicate_of_txn_id", sa.Uuid(), nullable=True),
        sa.Column("reconciliation_status", sa.String(length=32), nullable=False),
        sa.Column("matched_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["statement_id"], ["bank_statement_imports.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_bank_statement_transactions_direction", "bank_statement_transactions", ["direction"]
    )
    op.create_index(
        "ix_bank_statement_transactions_invoice_reference",
        "bank_statement_transactions",
        ["invoice_reference"],
    )
    op.create_index(
        "ix_bank_statement_transactions_organization_id",
        "bank_statement_transactions",
        ["organization_id"],
    )
    op.create_index(
        "ix_bank_statement_transactions_reconciliation_status",
        "bank_statement_transactions",
        ["reconciliation_status"],
    )
    op.create_index(
        "ix_bank_statement_transactions_reference_number",
        "bank_statement_transactions",
        ["reference_number"],
    )
    op.create_index(
        "ix_bank_statement_transactions_statement_id",
        "bank_statement_transactions",
        ["statement_id"],
    )
    op.create_index(
        "ix_bank_statement_transactions_txn_date", "bank_statement_transactions", ["txn_date"]
    )
    op.create_index(
        "ix_bank_statement_transactions_utr_number", "bank_statement_transactions", ["utr_number"]
    )

    op.create_table(
        "accounting_reconciliation_entries",
        sa.Column("tally_connection_id", sa.Uuid(), nullable=True),
        sa.Column("tally_voucher_id", sa.Uuid(), nullable=True),
        sa.Column("external_key", sa.String(length=255), nullable=False),
        sa.Column("source_kind", sa.String(length=32), nullable=False),
        sa.Column(
            "expected_direction",
            sa.Enum("CREDIT", "DEBIT", name="bank_statement_direction", native_enum=False),
            nullable=False,
        ),
        sa.Column("entry_date", sa.Date(), nullable=False),
        sa.Column("voucher_number", sa.String(length=128), nullable=True),
        sa.Column("reference_number", sa.String(length=128), nullable=True),
        sa.Column("party_name", sa.String(length=255), nullable=True),
        sa.Column("narration", sa.Text(), nullable=True),
        sa.Column("amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("matched_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("reconciliation_status", sa.String(length=32), nullable=False),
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
            "tally_connection_id",
            "external_key",
            name="uq_recon_entry_org_conn_extkey",
        ),
    )
    op.create_index(
        "ix_accounting_reconciliation_entries_entry_date",
        "accounting_reconciliation_entries",
        ["entry_date"],
    )
    op.create_index(
        "ix_accounting_reconciliation_entries_expected_direction",
        "accounting_reconciliation_entries",
        ["expected_direction"],
    )
    op.create_index(
        "ix_accounting_reconciliation_entries_organization_id",
        "accounting_reconciliation_entries",
        ["organization_id"],
    )
    op.create_index(
        "ix_accounting_reconciliation_entries_party_name",
        "accounting_reconciliation_entries",
        ["party_name"],
    )
    op.create_index(
        "ix_accounting_reconciliation_entries_reconciliation_status",
        "accounting_reconciliation_entries",
        ["reconciliation_status"],
    )
    op.create_index(
        "ix_accounting_reconciliation_entries_reference_number",
        "accounting_reconciliation_entries",
        ["reference_number"],
    )
    op.create_index(
        "ix_accounting_reconciliation_entries_source_kind",
        "accounting_reconciliation_entries",
        ["source_kind"],
    )
    op.create_index(
        "ix_accounting_reconciliation_entries_tally_connection_id",
        "accounting_reconciliation_entries",
        ["tally_connection_id"],
    )
    op.create_index(
        "ix_accounting_reconciliation_entries_tally_voucher_id",
        "accounting_reconciliation_entries",
        ["tally_voucher_id"],
    )
    op.create_index(
        "ix_accounting_reconciliation_entries_voucher_number",
        "accounting_reconciliation_entries",
        ["voucher_number"],
    )

    op.create_table(
        "reconciliation_matches",
        sa.Column("statement_id", sa.Uuid(), nullable=True),
        sa.Column(
            "match_type",
            sa.Enum(
                "ONE_TO_ONE",
                "ONE_TO_MANY",
                "MANY_TO_ONE",
                name="reconciliation_match_type",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("match_mode", sa.String(length=16), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "SUGGESTED",
                "ACCEPTED",
                "REJECTED",
                "SETTLEMENT_DRAFTED",
                "PENDING_REVIEWER",
                "PENDING_CHECKER",
                "APPROVED",
                "POSTED",
                "FAILED",
                name="reconciliation_match_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("confidence_score", sa.Float(), nullable=False),
        sa.Column("explanation", sa.JSON(), nullable=False),
        sa.Column("bank_total_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("accounting_total_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("amount_difference", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("date_difference_days", sa.Integer(), nullable=False),
        sa.Column("is_partial_payment", sa.Boolean(), nullable=False),
        sa.Column("bank_ledger_name", sa.String(length=255), nullable=True),
        sa.Column("tally_voucher_id", sa.Uuid(), nullable=True),
        sa.Column("workflow_instance_id", sa.Uuid(), nullable=True),
        sa.Column("posting_result", sa.JSON(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["statement_id"], ["bank_statement_imports.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["tally_voucher_id"], ["tally_vouchers.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["workflow_instance_id"], ["workflow_instances.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_reconciliation_matches_match_type", "reconciliation_matches", ["match_type"])
    op.create_index(
        "ix_reconciliation_matches_organization_id", "reconciliation_matches", ["organization_id"]
    )
    op.create_index("ix_reconciliation_matches_statement_id", "reconciliation_matches", ["statement_id"])
    op.create_index("ix_reconciliation_matches_status", "reconciliation_matches", ["status"])
    op.create_index(
        "ix_reconciliation_matches_tally_voucher_id",
        "reconciliation_matches",
        ["tally_voucher_id"],
    )
    op.create_index(
        "ix_reconciliation_matches_workflow_instance_id",
        "reconciliation_matches",
        ["workflow_instance_id"],
    )

    op.create_table(
        "reconciliation_match_bank_links",
        sa.Column("match_id", sa.Uuid(), nullable=False),
        sa.Column("bank_transaction_id", sa.Uuid(), nullable=False),
        sa.Column("allocated_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["bank_transaction_id"], ["bank_statement_transactions.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["match_id"], ["reconciliation_matches.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_reconciliation_match_bank_links_bank_transaction_id",
        "reconciliation_match_bank_links",
        ["bank_transaction_id"],
    )
    op.create_index(
        "ix_reconciliation_match_bank_links_match_id",
        "reconciliation_match_bank_links",
        ["match_id"],
    )
    op.create_index(
        "ix_reconciliation_match_bank_links_organization_id",
        "reconciliation_match_bank_links",
        ["organization_id"],
    )

    op.create_table(
        "reconciliation_match_entry_links",
        sa.Column("match_id", sa.Uuid(), nullable=False),
        sa.Column("accounting_entry_id", sa.Uuid(), nullable=False),
        sa.Column("allocated_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["accounting_entry_id"], ["accounting_reconciliation_entries.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["match_id"], ["reconciliation_matches.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_reconciliation_match_entry_links_accounting_entry_id",
        "reconciliation_match_entry_links",
        ["accounting_entry_id"],
    )
    op.create_index(
        "ix_reconciliation_match_entry_links_match_id",
        "reconciliation_match_entry_links",
        ["match_id"],
    )
    op.create_index(
        "ix_reconciliation_match_entry_links_organization_id",
        "reconciliation_match_entry_links",
        ["organization_id"],
    )

    if bind.dialect.name == "postgresql":
        for tbl in RECON_TABLES:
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
        for tbl in RECON_TABLES:
            op.execute(f"DROP POLICY IF EXISTS {tbl}_tenant_isolation ON {tbl};")
            op.execute(f"ALTER TABLE {tbl} NO FORCE ROW LEVEL SECURITY;")
            op.execute(f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY;")

    op.drop_table("reconciliation_match_entry_links")
    op.drop_table("reconciliation_match_bank_links")
    op.drop_table("reconciliation_matches")
    op.drop_table("accounting_reconciliation_entries")
    op.drop_table("bank_statement_transactions")
    op.drop_table("bank_statement_imports")
