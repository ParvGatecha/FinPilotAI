"""work_order_to_billing

Revision ID: 010_work_orders
Revises: 009_ar_ap_aging
Create Date: 2026-11-25 16:08:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "010_work_orders"
down_revision: str | Sequence[str] | None = "009_ar_ap_aging"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

WO_TABLES = (
    "work_order_projects",
    "work_order_activities",
    "work_order_site_photos",
    "work_order_measurement_sheets",
    "work_order_billings",
)


def upgrade() -> None:
    bind = op.get_bind()

    op.create_table(
        "work_order_projects",
        sa.Column("source_document_id", sa.Uuid(), nullable=False),
        sa.Column("draft_sales_order_id", sa.Uuid(), nullable=True),
        sa.Column("sales_order_workflow_id", sa.Uuid(), nullable=True),
        sa.Column("tally_connection_id", sa.Uuid(), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("work_order_number", sa.String(length=128), nullable=False),
        sa.Column("work_order_date", sa.Date(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("customer_name", sa.String(length=255), nullable=False),
        sa.Column("customer_gstin", sa.String(length=15), nullable=True),
        sa.Column("customer_email", sa.String(length=320), nullable=True),
        sa.Column("customer_phone", sa.String(length=32), nullable=True),
        sa.Column("scope_of_work", sa.Text(), nullable=False),
        sa.Column("payment_terms", sa.String(length=128), nullable=True),
        sa.Column("line_items", sa.JSON(), nullable=False),
        sa.Column("total_contract_value", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "PENDING_SALES_ORDER_REVIEW",
                "SALES_ORDER_REJECTED",
                "IN_PROGRESS",
                "MEASUREMENT_SUBMITTED",
                "READY_FOR_BILLING",
                "INVOICE_PENDING_APPROVAL",
                "BILLED",
                name="work_order_project_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["user_profiles.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["draft_sales_order_id"], ["trade_orders.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["sales_order_workflow_id"], ["workflow_instances.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["source_document_id"], ["documents.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["tally_connection_id"], ["tally_connections.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_work_order_projects_customer_name", "work_order_projects", ["customer_name"])
    op.create_index(
        "ix_work_order_projects_draft_sales_order_id",
        "work_order_projects",
        ["draft_sales_order_id"],
    )
    op.create_index(
        "ix_work_order_projects_organization_id", "work_order_projects", ["organization_id"]
    )
    op.create_index(
        "ix_work_order_projects_sales_order_workflow_id",
        "work_order_projects",
        ["sales_order_workflow_id"],
    )
    op.create_index(
        "ix_work_order_projects_source_document_id", "work_order_projects", ["source_document_id"]
    )
    op.create_index("ix_work_order_projects_status", "work_order_projects", ["status"])
    op.create_index(
        "ix_work_order_projects_tally_connection_id",
        "work_order_projects",
        ["tally_connection_id"],
    )
    op.create_index(
        "ix_work_order_projects_work_order_number", "work_order_projects", ["work_order_number"]
    )

    op.create_table(
        "work_order_activities",
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("sequence_order", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("scope_description", sa.Text(), nullable=True),
        sa.Column("unit", sa.String(length=32), nullable=False),
        sa.Column("planned_quantity", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("completed_quantity", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("unit_price", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("assigned_employee_id", sa.Uuid(), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "PENDING",
                "ASSIGNED",
                "IN_PROGRESS",
                "BLOCKED",
                "COMPLETED",
                name="work_order_activity_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("remarks", sa.Text(), nullable=True),
        sa.Column("last_reminded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["assigned_employee_id"], ["user_profiles.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["project_id"], ["work_order_projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_work_order_activities_assigned_employee_id",
        "work_order_activities",
        ["assigned_employee_id"],
    )
    op.create_index("ix_work_order_activities_due_date", "work_order_activities", ["due_date"])
    op.create_index(
        "ix_work_order_activities_organization_id", "work_order_activities", ["organization_id"]
    )
    op.create_index("ix_work_order_activities_project_id", "work_order_activities", ["project_id"])
    op.create_index("ix_work_order_activities_status", "work_order_activities", ["status"])

    op.create_table(
        "work_order_site_photos",
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("activity_id", sa.Uuid(), nullable=False),
        sa.Column("uploaded_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("content_type", sa.String(length=120), nullable=False),
        sa.Column("file_size_bytes", sa.Integer(), nullable=False),
        sa.Column("file_sha256", sa.String(length=64), nullable=False),
        sa.Column("storage_path", sa.String(length=500), nullable=False),
        sa.Column("caption", sa.String(length=300), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["activity_id"], ["work_order_activities.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["project_id"], ["work_order_projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["uploaded_by_user_id"], ["user_profiles.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_work_order_site_photos_activity_id", "work_order_site_photos", ["activity_id"]
    )
    op.create_index(
        "ix_work_order_site_photos_organization_id", "work_order_site_photos", ["organization_id"]
    )
    op.create_index(
        "ix_work_order_site_photos_project_id", "work_order_site_photos", ["project_id"]
    )

    op.create_table(
        "work_order_measurement_sheets",
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("revision_number", sa.Integer(), nullable=False),
        sa.Column("workflow_instance_id", sa.Uuid(), nullable=True),
        sa.Column("submitted_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("approved_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("line_measurements", sa.JSON(), nullable=False),
        sa.Column("taxable_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("gst_rate", sa.Numeric(precision=8, scale=4), nullable=False),
        sa.Column("gst_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("total_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("rejection_reason", sa.Text(), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "PENDING_APPROVAL",
                "APPROVED",
                "REJECTED",
                name="measurement_sheet_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["approved_by_user_id"], ["user_profiles.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["project_id"], ["work_order_projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["submitted_by_user_id"], ["user_profiles.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["workflow_instance_id"], ["workflow_instances.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_work_order_measurement_sheets_organization_id",
        "work_order_measurement_sheets",
        ["organization_id"],
    )
    op.create_index(
        "ix_work_order_measurement_sheets_project_id",
        "work_order_measurement_sheets",
        ["project_id"],
    )
    op.create_index(
        "ix_work_order_measurement_sheets_status",
        "work_order_measurement_sheets",
        ["status"],
    )
    op.create_index(
        "ix_work_order_measurement_sheets_workflow_instance_id",
        "work_order_measurement_sheets",
        ["workflow_instance_id"],
    )

    op.create_table(
        "work_order_billings",
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("measurement_sheet_id", sa.Uuid(), nullable=False),
        sa.Column("tally_voucher_id", sa.Uuid(), nullable=True),
        sa.Column("workflow_instance_id", sa.Uuid(), nullable=True),
        sa.Column("aging_invoice_id", sa.Uuid(), nullable=True),
        sa.Column("invoice_number", sa.String(length=128), nullable=False),
        sa.Column("invoice_date", sa.Date(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("taxable_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("cgst_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("sgst_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("igst_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("total_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "DRAFT",
                "PENDING_REVIEWER",
                "PENDING_CHECKER",
                "APPROVED",
                "POSTED",
                "REJECTED",
                "FAILED",
                name="work_order_billing_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("posting_result", sa.JSON(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["aging_invoice_id"], ["aging_invoices.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["measurement_sheet_id"], ["work_order_measurement_sheets.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["project_id"], ["work_order_projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tally_voucher_id"], ["tally_vouchers.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["workflow_instance_id"], ["workflow_instances.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_work_order_billings_aging_invoice_id", "work_order_billings", ["aging_invoice_id"]
    )
    op.create_index(
        "ix_work_order_billings_invoice_number", "work_order_billings", ["invoice_number"]
    )
    op.create_index(
        "ix_work_order_billings_measurement_sheet_id",
        "work_order_billings",
        ["measurement_sheet_id"],
    )
    op.create_index(
        "ix_work_order_billings_organization_id", "work_order_billings", ["organization_id"]
    )
    op.create_index("ix_work_order_billings_project_id", "work_order_billings", ["project_id"])
    op.create_index("ix_work_order_billings_status", "work_order_billings", ["status"])
    op.create_index(
        "ix_work_order_billings_tally_voucher_id", "work_order_billings", ["tally_voucher_id"]
    )
    op.create_index(
        "ix_work_order_billings_workflow_instance_id",
        "work_order_billings",
        ["workflow_instance_id"],
    )

    if bind.dialect.name == "postgresql":
        for tbl in WO_TABLES:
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
        for tbl in WO_TABLES:
            op.execute(f"DROP POLICY IF EXISTS {tbl}_tenant_isolation ON {tbl};")
            op.execute(f"ALTER TABLE {tbl} NO FORCE ROW LEVEL SECURITY;")
            op.execute(f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY;")

    op.drop_table("work_order_billings")
    op.drop_table("work_order_measurement_sheets")
    op.drop_table("work_order_site_photos")
    op.drop_table("work_order_activities")
    op.drop_table("work_order_projects")
