"""journal_excel_automation

Revision ID: 007_journal_excel
Revises: 006_sales_purchase
Create Date: 2026-11-25 12:35:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "007_journal_excel"
down_revision: str | Sequence[str] | None = "006_sales_purchase"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JOURNAL_TABLES = (
    "journal_mapping_rules",
    "journal_import_batches",
    "journal_import_rows",
    "journal_draft_vouchers",
)


def upgrade() -> None:
    bind = op.get_bind()

    op.create_table(
        "journal_mapping_rules",
        sa.Column("rule_name", sa.String(length=128), nullable=False),
        sa.Column("match_field", sa.String(length=32), nullable=False),
        sa.Column("pattern", sa.String(length=255), nullable=False),
        sa.Column("is_regex", sa.Boolean(), nullable=False),
        sa.Column("target_ledger_name", sa.String(length=255), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_journal_mapping_rules_organization_id",
        "journal_mapping_rules",
        ["organization_id"],
    )

    op.create_table(
        "journal_import_batches",
        sa.Column("company_id", sa.Uuid(), nullable=True),
        sa.Column("tally_connection_id", sa.Uuid(), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("content_type", sa.String(length=120), nullable=False),
        sa.Column("file_size_bytes", sa.Integer(), nullable=False),
        sa.Column("file_sha256", sa.String(length=64), nullable=False),
        sa.Column("raw_file_base64", sa.Text(), nullable=False),
        sa.Column("available_sheets", sa.JSON(), nullable=False),
        sa.Column("selected_sheet", sa.String(length=128), nullable=True),
        sa.Column("header_row_index", sa.Integer(), nullable=False),
        sa.Column("detected_columns", sa.JSON(), nullable=False),
        sa.Column("column_mapping", sa.JSON(), nullable=False),
        sa.Column("raw_preview_rows", sa.JSON(), nullable=False),
        sa.Column("grouping_mode", sa.String(length=32), nullable=False),
        sa.Column("default_offset_ledger", sa.String(length=255), nullable=True),
        sa.Column("use_llm_suggestions", sa.Boolean(), nullable=False),
        sa.Column("debit_total", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("credit_total", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("total_rows", sa.Integer(), nullable=False),
        sa.Column("valid_rows", sa.Integer(), nullable=False),
        sa.Column("unmapped_rows", sa.Integer(), nullable=False),
        sa.Column("error_rows", sa.Integer(), nullable=False),
        sa.Column("duplicate_rows", sa.Integer(), nullable=False),
        sa.Column("is_balanced", sa.Boolean(), nullable=False),
        sa.Column("validation_report", sa.JSON(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "UPLOADED",
                "MAPPED",
                "DRAFT_GENERATED",
                "PENDING_REVIEWER",
                "PENDING_CHECKER",
                "APPROVED",
                "POSTED",
                "REJECTED",
                "FAILED",
                name="journal_batch_status",
                native_enum=False,
            ),
            nullable=False,
        ),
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
    op.create_index(
        "ix_journal_import_batches_company_id", "journal_import_batches", ["company_id"]
    )
    op.create_index(
        "ix_journal_import_batches_file_sha256", "journal_import_batches", ["file_sha256"]
    )
    op.create_index(
        "ix_journal_import_batches_organization_id", "journal_import_batches", ["organization_id"]
    )
    op.create_index("ix_journal_import_batches_status", "journal_import_batches", ["status"])
    op.create_index(
        "ix_journal_import_batches_tally_connection_id",
        "journal_import_batches",
        ["tally_connection_id"],
    )

    op.create_table(
        "journal_import_rows",
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("row_number", sa.Integer(), nullable=False),
        sa.Column("entry_date", sa.Date(), nullable=True),
        sa.Column("reference", sa.String(length=128), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("raw_row", sa.JSON(), nullable=False),
        sa.Column("source_ledger_name", sa.String(length=255), nullable=True),
        sa.Column("dr_cr", sa.String(length=8), nullable=True),
        sa.Column("debit_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("credit_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("suggested_ledger", sa.String(length=255), nullable=True),
        sa.Column("suggestion_confidence", sa.Float(), nullable=False),
        sa.Column("suggestion_source", sa.String(length=32), nullable=False),
        sa.Column("llm_suggestion", sa.JSON(), nullable=True),
        sa.Column("final_ledger", sa.String(length=255), nullable=True),
        sa.Column("mapping_status", sa.String(length=32), nullable=False),
        sa.Column("offset_ledger", sa.String(length=255), nullable=True),
        sa.Column("is_duplicate", sa.Boolean(), nullable=False),
        sa.Column("duplicate_of_row", sa.Integer(), nullable=True),
        sa.Column("is_excluded", sa.Boolean(), nullable=False),
        sa.Column("validation_issues", sa.JSON(), nullable=False),
        sa.Column("is_valid", sa.Boolean(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["batch_id"], ["journal_import_batches.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_journal_import_rows_batch_id", "journal_import_rows", ["batch_id"])
    op.create_index(
        "ix_journal_import_rows_organization_id", "journal_import_rows", ["organization_id"]
    )

    op.create_table(
        "journal_draft_vouchers",
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("tally_connection_id", sa.Uuid(), nullable=False),
        sa.Column("tally_voucher_id", sa.Uuid(), nullable=True),
        sa.Column("workflow_instance_id", sa.Uuid(), nullable=True),
        sa.Column("voucher_reference", sa.String(length=128), nullable=False),
        sa.Column("voucher_date", sa.Date(), nullable=False),
        sa.Column("narration", sa.Text(), nullable=True),
        sa.Column("debit_total", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("credit_total", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("entry_count", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "UPLOADED",
                "MAPPED",
                "DRAFT_GENERATED",
                "PENDING_REVIEWER",
                "PENDING_CHECKER",
                "APPROVED",
                "POSTED",
                "REJECTED",
                "FAILED",
                name="journal_batch_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("posting_result", sa.JSON(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["batch_id"], ["journal_import_batches.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["tally_connection_id"], ["tally_connections.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["tally_voucher_id"], ["tally_vouchers.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["workflow_instance_id"], ["workflow_instances.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_journal_draft_vouchers_batch_id", "journal_draft_vouchers", ["batch_id"])
    op.create_index(
        "ix_journal_draft_vouchers_organization_id",
        "journal_draft_vouchers",
        ["organization_id"],
    )
    op.create_index("ix_journal_draft_vouchers_status", "journal_draft_vouchers", ["status"])
    op.create_index(
        "ix_journal_draft_vouchers_tally_connection_id",
        "journal_draft_vouchers",
        ["tally_connection_id"],
    )
    op.create_index(
        "ix_journal_draft_vouchers_tally_voucher_id",
        "journal_draft_vouchers",
        ["tally_voucher_id"],
    )
    op.create_index(
        "ix_journal_draft_vouchers_workflow_instance_id",
        "journal_draft_vouchers",
        ["workflow_instance_id"],
    )

    if bind.dialect.name == "postgresql":
        for tbl in JOURNAL_TABLES:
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
        for tbl in JOURNAL_TABLES:
            op.execute(f"DROP POLICY IF EXISTS {tbl}_tenant_isolation ON {tbl};")
            op.execute(f"ALTER TABLE {tbl} NO FORCE ROW LEVEL SECURITY;")
            op.execute(f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY;")

    op.drop_table("journal_draft_vouchers")
    op.drop_table("journal_import_rows")
    op.drop_table("journal_import_batches")
    op.drop_table("journal_mapping_rules")
