"""document_intelligence

Revision ID: 004_document_intelligence
Revises: 003_tally_integration
Create Date: 2026-11-25 11:55:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "004_document_intelligence"
down_revision: str | Sequence[str] | None = "003_tally_integration"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DOC_TABLES = ("documents", "document_pages")


def upgrade() -> None:
    bind = op.get_bind()

    op.create_table(
        "documents",
        sa.Column("company_id", sa.Uuid(), nullable=True),
        sa.Column("uploaded_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("content_type", sa.String(length=120), nullable=False),
        sa.Column("file_size_bytes", sa.Integer(), nullable=False),
        sa.Column("file_sha256", sa.String(length=64), nullable=False),
        sa.Column("storage_path", sa.String(length=500), nullable=False),
        sa.Column(
            "document_type",
            sa.Enum(
                "SALES_INVOICE",
                "PURCHASE_INVOICE",
                "PURCHASE_ORDER",
                "SALES_ORDER",
                "DEBIT_NOTE",
                "CREDIT_NOTE",
                "E_WAY_BILL",
                "BANK_STATEMENT",
                "WORK_ORDER",
                "EXPENSE_RECEIPT",
                "UNKNOWN",
                name="document_type",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("classification_confidence", sa.Float(), nullable=False),
        sa.Column(
            "pipeline_stage",
            sa.Enum(
                "UPLOADED",
                "FILE_VALIDATION",
                "PDF_IMAGE_PROCESSING",
                "OCR",
                "CLASSIFICATION",
                "EXTRACTION",
                "SCHEMA_VALIDATION",
                "BUSINESS_RULE_VALIDATION",
                "HUMAN_REVIEW",
                "APPROVAL",
                name="document_pipeline_stage",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "UPLOADED",
                "PROCESSING",
                "NEEDS_REVIEW",
                "VALIDATED",
                "APPROVED",
                "REJECTED",
                "FAILED",
                name="document_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("ocr_used", sa.Boolean(), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=False),
        sa.Column("image_quality_score", sa.Float(), nullable=True),
        sa.Column("extracted_text", sa.Text(), nullable=True),
        sa.Column("extracted_data", sa.JSON(), nullable=True),
        sa.Column("computed_totals", sa.JSON(), nullable=True),
        sa.Column("field_evidence", sa.JSON(), nullable=True),
        sa.Column("validation_errors", sa.JSON(), nullable=False),
        sa.Column("overall_confidence", sa.Float(), nullable=False),
        sa.Column("is_duplicate", sa.Boolean(), nullable=False),
        sa.Column("duplicate_of_document_id", sa.Uuid(), nullable=True),
        sa.Column("approval_request_id", sa.Uuid(), nullable=True),
        sa.Column("reviewed_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["approval_request_id"], ["approval_requests.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["duplicate_of_document_id"], ["documents.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["reviewed_by_user_id"], ["user_profiles.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["uploaded_by_user_id"], ["user_profiles.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_documents_approval_request_id", "documents", ["approval_request_id"])
    op.create_index("ix_documents_company_id", "documents", ["company_id"])
    op.create_index("ix_documents_document_type", "documents", ["document_type"])
    op.create_index("ix_documents_file_sha256", "documents", ["file_sha256"])
    op.create_index("ix_documents_is_duplicate", "documents", ["is_duplicate"])
    op.create_index("ix_documents_organization_id", "documents", ["organization_id"])
    op.create_index("ix_documents_status", "documents", ["status"])
    op.create_index("ix_documents_uploaded_by_user_id", "documents", ["uploaded_by_user_id"])

    op.create_table(
        "document_pages",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("extraction_method", sa.String(length=32), nullable=False),
        sa.Column("ocr_confidence", sa.Float(), nullable=False),
        sa.Column("raw_text", sa.Text(), nullable=False),
        sa.Column("ocr_blocks", sa.JSON(), nullable=False),
        sa.Column("image_quality", sa.JSON(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_document_pages_document_id", "document_pages", ["document_id"])
    op.create_index("ix_document_pages_organization_id", "document_pages", ["organization_id"])

    if bind.dialect.name == "postgresql":
        for table_name in DOC_TABLES:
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
        for table_name in DOC_TABLES:
            op.execute(f"DROP POLICY IF EXISTS {table_name}_tenant_isolation ON {table_name};")
            op.execute(f"ALTER TABLE {table_name} DISABLE ROW LEVEL SECURITY;")

    op.drop_table("document_pages")
    op.drop_table("documents")
