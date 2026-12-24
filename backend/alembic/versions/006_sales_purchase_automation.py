"""sales_purchase_automation

Revision ID: 006_sales_purchase
Revises: 005_workflows_approvals
Create Date: 2026-11-25 12:25:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "006_sales_purchase"
down_revision: str | Sequence[str] | None = "005_workflows_approvals"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TRADE_TABLES = (
    "ingestion_channels",
    "trade_orders",
    "trade_transactions",
    "eway_bills",
)


def upgrade() -> None:
    bind = op.get_bind()

    op.create_table(
        "ingestion_channels",
        sa.Column(
            "channel_type",
            sa.Enum("UPLOAD", "EMAIL", "WHATSAPP_BUSINESS", name="ingestion_channel_type", native_enum=False),
            nullable=False,
        ),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column("inbox_address", sa.String(length=320), nullable=True),
        sa.Column("whatsapp_phone_number_id", sa.String(length=64), nullable=True),
        sa.Column("webhook_secret_hash", sa.String(length=64), nullable=True),
        sa.Column("allowed_senders", sa.JSON(), nullable=False),
        sa.Column("default_company_id", sa.Uuid(), nullable=True),
        sa.Column("default_tally_connection_id", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["default_company_id"], ["companies.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["default_tally_connection_id"], ["tally_connections.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "channel_type", name="uq_ingestion_channel_org_type"),
    )
    op.create_index("ix_ingestion_channels_channel_type", "ingestion_channels", ["channel_type"])
    op.create_index(
        "ix_ingestion_channels_organization_id", "ingestion_channels", ["organization_id"]
    )

    op.create_table(
        "trade_orders",
        sa.Column("source_document_id", sa.Uuid(), nullable=False),
        sa.Column("order_type", sa.String(length=32), nullable=False),
        sa.Column("order_number", sa.String(length=128), nullable=True),
        sa.Column("order_date", sa.Date(), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("party_name", sa.String(length=255), nullable=True),
        sa.Column("party_gstin", sa.String(length=15), nullable=True),
        sa.Column("matched_party_ledger", sa.String(length=255), nullable=True),
        sa.Column("line_items", sa.JSON(), nullable=False),
        sa.Column("total_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["source_document_id"], ["documents.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_trade_orders_order_number", "trade_orders", ["order_number"])
    op.create_index("ix_trade_orders_order_type", "trade_orders", ["order_type"])
    op.create_index("ix_trade_orders_organization_id", "trade_orders", ["organization_id"])
    op.create_index("ix_trade_orders_source_document_id", "trade_orders", ["source_document_id"])
    op.create_index("ix_trade_orders_status", "trade_orders", ["status"])

    op.create_table(
        "trade_transactions",
        sa.Column("source_document_id", sa.Uuid(), nullable=False),
        sa.Column(
            "original_document_type",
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
        sa.Column(
            "accounting_interpretation",
            sa.Enum(
                "LEDGER_VOUCHER",
                "ORDER_RECORD",
                "TRANSPORT_COMPLIANCE_ATTACHMENT",
                name="accounting_interpretation",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column(
            "flow_side",
            sa.Enum("SALES", "PURCHASE", "COMPLIANCE", name="trade_flow_side", native_enum=False),
            nullable=False,
        ),
        sa.Column(
            "channel",
            sa.Enum("UPLOAD", "EMAIL", "WHATSAPP_BUSINESS", name="ingestion_channel_type", native_enum=False),
            nullable=False,
        ),
        sa.Column("document_number", sa.String(length=128), nullable=True),
        sa.Column("document_date", sa.Date(), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("party_name", sa.String(length=255), nullable=True),
        sa.Column("party_gstin", sa.String(length=15), nullable=True),
        sa.Column("matched_party_ledger", sa.String(length=255), nullable=True),
        sa.Column("party_match_confidence", sa.Float(), nullable=False),
        sa.Column("party_match_status", sa.String(length=32), nullable=False),
        sa.Column("suggested_base_ledger", sa.String(length=255), nullable=True),
        sa.Column("suggested_tax_ledgers", sa.JSON(), nullable=False),
        sa.Column("ledger_mapping_status", sa.String(length=32), nullable=False),
        sa.Column("matched_stock_items", sa.JSON(), nullable=False),
        sa.Column("taxable_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("cgst_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("sgst_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("igst_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("total_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("tally_connection_id", sa.Uuid(), nullable=True),
        sa.Column("tally_voucher_id", sa.Uuid(), nullable=True),
        sa.Column("workflow_instance_id", sa.Uuid(), nullable=True),
        sa.Column("linked_order_id", sa.Uuid(), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "INGESTED",
                "NEEDS_MAPPING",
                "DRAFT_CREATED",
                "PENDING_REVIEWER",
                "PENDING_CHECKER",
                "APPROVED",
                "POSTED",
                "ORDER_RECORDED",
                "EWAY_LINKED",
                "REJECTED",
                "FAILED",
                name="trade_transaction_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("validation_warnings", sa.JSON(), nullable=False),
        sa.Column("posting_result", sa.JSON(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["linked_order_id"], ["trade_orders.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["source_document_id"], ["documents.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["tally_connection_id"], ["tally_connections.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["tally_voucher_id"], ["tally_vouchers.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["workflow_instance_id"], ["workflow_instances.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_trade_transactions_accounting_interpretation",
        "trade_transactions",
        ["accounting_interpretation"],
    )
    op.create_index("ix_trade_transactions_document_number", "trade_transactions", ["document_number"])
    op.create_index("ix_trade_transactions_flow_side", "trade_transactions", ["flow_side"])
    op.create_index("ix_trade_transactions_linked_order_id", "trade_transactions", ["linked_order_id"])
    op.create_index(
        "ix_trade_transactions_organization_id", "trade_transactions", ["organization_id"]
    )
    op.create_index(
        "ix_trade_transactions_original_document_type",
        "trade_transactions",
        ["original_document_type"],
    )
    op.create_index(
        "ix_trade_transactions_source_document_id", "trade_transactions", ["source_document_id"]
    )
    op.create_index("ix_trade_transactions_status", "trade_transactions", ["status"])
    op.create_index(
        "ix_trade_transactions_tally_connection_id", "trade_transactions", ["tally_connection_id"]
    )
    op.create_index(
        "ix_trade_transactions_tally_voucher_id", "trade_transactions", ["tally_voucher_id"]
    )
    op.create_index(
        "ix_trade_transactions_workflow_instance_id",
        "trade_transactions",
        ["workflow_instance_id"],
    )

    op.create_table(
        "eway_bills",
        sa.Column("source_document_id", sa.Uuid(), nullable=False),
        sa.Column("trade_transaction_id", sa.Uuid(), nullable=False),
        sa.Column("ewb_number", sa.String(length=64), nullable=True),
        sa.Column("ewb_date", sa.Date(), nullable=True),
        sa.Column("valid_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("transporter_id", sa.String(length=64), nullable=True),
        sa.Column("vehicle_no", sa.String(length=32), nullable=True),
        sa.Column("linked_invoice_number", sa.String(length=128), nullable=True),
        sa.Column("linked_trade_transaction_id", sa.Uuid(), nullable=True),
        sa.Column("link_status", sa.String(length=32), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["linked_trade_transaction_id"], ["trade_transactions.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["source_document_id"], ["documents.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["trade_transaction_id"], ["trade_transactions.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_eway_bills_ewb_number", "eway_bills", ["ewb_number"])
    op.create_index(
        "ix_eway_bills_linked_trade_transaction_id",
        "eway_bills",
        ["linked_trade_transaction_id"],
    )
    op.create_index("ix_eway_bills_organization_id", "eway_bills", ["organization_id"])
    op.create_index("ix_eway_bills_source_document_id", "eway_bills", ["source_document_id"])
    op.create_index("ix_eway_bills_trade_transaction_id", "eway_bills", ["trade_transaction_id"])

    if bind.dialect.name == "postgresql":
        for table_name in TRADE_TABLES:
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
        for table_name in TRADE_TABLES:
            op.execute(f"DROP POLICY IF EXISTS {table_name}_tenant_isolation ON {table_name};")
            op.execute(f"ALTER TABLE {table_name} DISABLE ROW LEVEL SECURITY;")

    op.drop_table("eway_bills")
    op.drop_table("trade_transactions")
    op.drop_table("trade_orders")
    op.drop_table("ingestion_channels")
