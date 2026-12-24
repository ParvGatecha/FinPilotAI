"""Models for sales/purchase automation, ingestion channels, orders, and e-way bills."""

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin
from app.modules.documents.models import DocumentType


class IngestionChannelType(enum.StrEnum):
    """Supported automated document ingestion channels."""

    UPLOAD = "upload"
    EMAIL = "email"
    WHATSAPP_BUSINESS = "whatsapp_business"


class AccountingInterpretation(enum.StrEnum):
    """Accounting treatment preserving source document semantics."""

    LEDGER_VOUCHER = "ledger_voucher"
    ORDER_RECORD = "order_record"
    TRANSPORT_COMPLIANCE_ATTACHMENT = "transport_compliance_attachment"


class TradeFlowSide(enum.StrEnum):
    """Commercial flow direction."""

    SALES = "sales"
    PURCHASE = "purchase"
    COMPLIANCE = "compliance"


class TradeTransactionStatus(enum.StrEnum):
    """Lifecycle status of an automated sales/purchase/compliance record."""

    INGESTED = "ingested"
    NEEDS_MAPPING = "needs_mapping"
    DRAFT_CREATED = "draft_created"
    PENDING_REVIEWER = "pending_reviewer"
    PENDING_CHECKER = "pending_checker"
    APPROVED = "approved"
    POSTED = "posted"
    ORDER_RECORDED = "order_recorded"
    EWAY_LINKED = "eway_linked"
    REJECTED = "rejected"
    FAILED = "failed"


class IngestionChannelConfig(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Per-organization Email and WhatsApp Business ingestion configuration."""

    __tablename__ = "ingestion_channels"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "channel_type",
            name="uq_ingestion_channel_org_type",
        ),
    )

    channel_type: Mapped[IngestionChannelType] = mapped_column(
        Enum(IngestionChannelType, name="ingestion_channel_type", native_enum=False),
        nullable=False,
        index=True,
    )
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    inbox_address: Mapped[str | None] = mapped_column(String(320), nullable=True)
    whatsapp_phone_number_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    webhook_secret_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    allowed_senders: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    default_company_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("companies.id", ondelete="SET NULL"),
        nullable=True,
    )
    default_tally_connection_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tally_connections.id", ondelete="SET NULL"),
        nullable=True,
    )


class TradeOrderRecord(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Non-posting commercial commitment record for Sales Orders and Purchase Orders."""

    __tablename__ = "trade_orders"

    source_document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("documents.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    order_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    order_number: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    order_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    party_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    party_gstin: Mapped[str | None] = mapped_column(String(15), nullable=True)
    matched_party_ledger: Mapped[str | None] = mapped_column(String(255), nullable=True)
    line_items: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    total_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open", index=True)


class TradeTransaction(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Unified sales/purchase automation record linking document, matching, workflow, and Tally."""

    __tablename__ = "trade_transactions"

    source_document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("documents.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    original_document_type: Mapped[DocumentType] = mapped_column(
        Enum(DocumentType, name="document_type", native_enum=False),
        nullable=False,
        index=True,
    )
    accounting_interpretation: Mapped[AccountingInterpretation] = mapped_column(
        Enum(AccountingInterpretation, name="accounting_interpretation", native_enum=False),
        nullable=False,
        index=True,
    )
    flow_side: Mapped[TradeFlowSide] = mapped_column(
        Enum(TradeFlowSide, name="trade_flow_side", native_enum=False),
        nullable=False,
        index=True,
    )
    channel: Mapped[IngestionChannelType] = mapped_column(
        Enum(IngestionChannelType, name="ingestion_channel_type", native_enum=False),
        nullable=False,
        default=IngestionChannelType.UPLOAD,
    )

    document_number: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    document_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    party_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    party_gstin: Mapped[str | None] = mapped_column(String(15), nullable=True)

    matched_party_ledger: Mapped[str | None] = mapped_column(String(255), nullable=True)
    party_match_confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    party_match_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unknown_party"
    )

    suggested_base_ledger: Mapped[str | None] = mapped_column(String(255), nullable=True)
    suggested_tax_ledgers: Mapped[dict[str, str]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    ledger_mapping_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unknown_ledger"
    )
    matched_stock_items: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )

    taxable_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    cgst_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    sgst_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    igst_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    total_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )

    tally_connection_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tally_connections.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    tally_voucher_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tally_vouchers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    workflow_instance_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workflow_instances.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    linked_order_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("trade_orders.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    status: Mapped[TradeTransactionStatus] = mapped_column(
        Enum(TradeTransactionStatus, name="trade_transaction_status", native_enum=False),
        nullable=False,
        default=TradeTransactionStatus.INGESTED,
        index=True,
    )
    validation_warnings: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    posting_result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class EWayBillRecord(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Transport & GST compliance attachment linked to invoices or orders."""

    __tablename__ = "eway_bills"

    source_document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("documents.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    trade_transaction_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("trade_transactions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    ewb_number: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    ewb_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    transporter_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    vehicle_no: Mapped[str | None] = mapped_column(String(32), nullable=True)
    linked_invoice_number: Mapped[str | None] = mapped_column(String(128), nullable=True)
    linked_trade_transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("trade_transactions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    link_status: Mapped[str] = mapped_column(String(32), nullable=False, default="unlinked")


class JournalBatchStatus(enum.StrEnum):
    """Lifecycle states for Excel journal preparation batches and draft vouchers."""

    UPLOADED = "uploaded"
    MAPPED = "mapped"
    DRAFT_GENERATED = "draft_generated"
    PENDING_REVIEWER = "pending_reviewer"
    PENDING_CHECKER = "pending_checker"
    APPROVED = "approved"
    POSTED = "posted"
    REJECTED = "rejected"
    FAILED = "failed"


class JournalMappingRule(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Organization-specific deterministic keyword/regex rules for journal ledger mapping."""

    __tablename__ = "journal_mapping_rules"

    rule_name: Mapped[str] = mapped_column(String(128), nullable=False)
    match_field: Mapped[str] = mapped_column(String(32), nullable=False, default="description")
    pattern: Mapped[str] = mapped_column(String(255), nullable=False)
    is_regex: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    target_ledger_name: Mapped[str] = mapped_column(String(255), nullable=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class JournalImportBatch(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Uploaded XLSX/CSV sheet batch with detected headers, mappings, and validation report."""

    __tablename__ = "journal_import_batches"

    company_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("companies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    tally_connection_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tally_connections.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(120), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    raw_file_base64: Mapped[str] = mapped_column(Text, nullable=False)

    available_sheets: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    selected_sheet: Mapped[str | None] = mapped_column(String(128), nullable=True)
    header_row_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    detected_columns: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    column_mapping: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    raw_preview_rows: Mapped[list[list[Any]]] = mapped_column(JSON, nullable=False, default=list)

    grouping_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="single_voucher")
    default_offset_ledger: Mapped[str | None] = mapped_column(String(255), nullable=True)
    use_llm_suggestions: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    debit_total: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    credit_total: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    total_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    valid_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unmapped_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duplicate_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_balanced: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    validation_report: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[JournalBatchStatus] = mapped_column(
        Enum(JournalBatchStatus, name="journal_batch_status", native_enum=False),
        nullable=False,
        default=JournalBatchStatus.UPLOADED,
        index=True,
    )


class JournalImportRow(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Normalized spreadsheet row with ledger suggestions, manual selection, and issues."""

    __tablename__ = "journal_import_rows"

    batch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("journal_import_batches.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    row_number: Mapped[int] = mapped_column(Integer, nullable=False)
    entry_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw_row: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)

    source_ledger_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    dr_cr: Mapped[str | None] = mapped_column(String(8), nullable=True)
    debit_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    credit_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )

    suggested_ledger: Mapped[str | None] = mapped_column(String(255), nullable=True)
    suggestion_confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    suggestion_source: Mapped[str] = mapped_column(String(32), nullable=False, default="none")
    llm_suggestion: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    final_ledger: Mapped[str | None] = mapped_column(String(255), nullable=True)
    mapping_status: Mapped[str] = mapped_column(String(32), nullable=False, default="unmapped")
    offset_ledger: Mapped[str | None] = mapped_column(String(255), nullable=True)

    is_duplicate: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    duplicate_of_row: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_excluded: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    validation_issues: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    is_valid: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class JournalDraftVoucher(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Generated Tally Journal voucher draft and approval workflow link."""

    __tablename__ = "journal_draft_vouchers"

    batch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("journal_import_batches.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tally_connection_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tally_connections.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    tally_voucher_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tally_vouchers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    workflow_instance_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workflow_instances.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    voucher_reference: Mapped[str] = mapped_column(String(128), nullable=False)
    voucher_date: Mapped[date] = mapped_column(Date, nullable=False)
    narration: Mapped[str | None] = mapped_column(Text, nullable=True)
    debit_total: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    credit_total: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    entry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[JournalBatchStatus] = mapped_column(
        Enum(JournalBatchStatus, name="journal_batch_status", native_enum=False),
        nullable=False,
        default=JournalBatchStatus.DRAFT_GENERATED,
        index=True,
    )
    posting_result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class EmailMailboxConfig(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Per-organization IMAP (Gmail) mailbox polling configuration and sync cursor."""

    __tablename__ = "email_mailbox_configs"
    __table_args__ = (UniqueConstraint("organization_id", name="uq_email_mailbox_org"),)

    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    auto_poll_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    imap_host: Mapped[str] = mapped_column(String(255), nullable=False, default="imap.gmail.com")
    imap_port: Mapped[int] = mapped_column(Integer, nullable=False, default=993)
    email_address: Mapped[str] = mapped_column(String(320), nullable=False)
    encrypted_app_password: Mapped[str | None] = mapped_column(Text, nullable=True)
    mailbox_folder: Mapped[str] = mapped_column(String(128), nullable=False, default="INBOX")
    allowed_senders: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    subject_filter: Mapped[str | None] = mapped_column(String(200), nullable=True)
    mark_as_read: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    default_company_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("companies.id", ondelete="SET NULL"),
        nullable=True,
    )
    default_tally_connection_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tally_connections.id", ondelete="SET NULL"),
        nullable=True,
    )
    configured_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="SET NULL"),
        nullable=True,
    )
    last_synced_uid: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_sync_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_sync_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_sync_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
