"""Pydantic schemas for sales & purchase automation, ingestion channels, orders, and e-way bills."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.modules.accounting.models import (
    AccountingInterpretation,
    IngestionChannelType,
    JournalBatchStatus,
    TradeFlowSide,
    TradeTransactionStatus,
)
from app.modules.documents.models import DocumentType


class IngestionChannelConfigUpsert(BaseModel):
    channel_type: IngestionChannelType
    is_enabled: bool = True
    inbox_address: str | None = Field(default=None, max_length=320)
    whatsapp_phone_number_id: str | None = Field(default=None, max_length=64)
    webhook_secret: str | None = Field(default=None, min_length=8, max_length=256)
    allowed_senders: list[str] = Field(default_factory=list)
    default_company_id: uuid.UUID | None = None
    default_tally_connection_id: uuid.UUID | None = None


class IngestionChannelConfigResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    channel_type: IngestionChannelType
    is_enabled: bool
    inbox_address: str | None
    whatsapp_phone_number_id: str | None
    allowed_senders: list[str]
    default_company_id: uuid.UUID | None
    default_tally_connection_id: uuid.UUID | None
    created_at: datetime


class EmailIngestionPayload(BaseModel):
    sender_email: str = Field(min_length=3, max_length=320)
    subject: str = Field(default="", max_length=500)
    filename: str = Field(min_length=1, max_length=255)
    content_type: str = Field(default="application/pdf", max_length=120)
    attachment_base64: str = Field(min_length=4)
    tally_connection_id: uuid.UUID | None = None
    company_id: uuid.UUID | None = None


class WhatsAppIngestionPayload(BaseModel):
    from_phone: str = Field(min_length=5, max_length=32)
    message_id: str = Field(default="", max_length=128)
    filename: str = Field(min_length=1, max_length=255)
    content_type: str = Field(default="image/png", max_length=120)
    media_base64: str = Field(min_length=4)
    tally_connection_id: uuid.UUID | None = None
    company_id: uuid.UUID | None = None


class TradeMappingUpdateRequest(BaseModel):
    matched_party_ledger: str = Field(min_length=1, max_length=255)
    suggested_base_ledger: str = Field(min_length=1, max_length=255)
    suggested_tax_ledgers: dict[str, str] = Field(default_factory=dict)
    assigned_reviewer_id: uuid.UUID | None = None
    assigned_checker_id: uuid.UUID | None = None


class MissingLedgerSpec(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    parent_name: str = Field(min_length=1, max_length=128)
    gstin: str | None = Field(default=None, max_length=20)
    tax_duty_head: str | None = Field(default=None, max_length=64)


class MissingStockItemSpec(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    unit: str = Field(default="Nos", min_length=1, max_length=32)
    hsn_sac: str | None = Field(default=None, max_length=32)


class CreateMissingLedgersRequest(BaseModel):
    ledgers: list[MissingLedgerSpec] | None = None
    stock_items: list[MissingStockItemSpec] | None = None
    tally_connection_id: uuid.UUID | None = None


class RetryTallyPostRequest(BaseModel):
    voucher_date: date | None = None
    comment: str | None = Field(default=None, max_length=500)


class TradeApprovalActionRequest(BaseModel):
    comment: str | None = Field(default=None, max_length=500)
    reason: str | None = Field(default=None, max_length=500)


class TradeOrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source_document_id: uuid.UUID
    order_type: str
    order_number: str | None
    order_date: date | None
    due_date: date | None
    party_name: str | None
    party_gstin: str | None
    matched_party_ledger: str | None
    line_items: list[dict[str, Any]]
    total_amount: Decimal
    status: str
    created_at: datetime


class EWayBillResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source_document_id: uuid.UUID
    trade_transaction_id: uuid.UUID
    ewb_number: str | None
    ewb_date: date | None
    transporter_id: str | None
    vehicle_no: str | None
    linked_invoice_number: str | None
    linked_trade_transaction_id: uuid.UUID | None
    link_status: str
    created_at: datetime


class TradeTransactionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    source_document_id: uuid.UUID
    original_document_type: DocumentType
    accounting_interpretation: AccountingInterpretation
    flow_side: TradeFlowSide
    channel: IngestionChannelType
    document_number: str | None
    document_date: date | None
    due_date: date | None
    party_name: str | None
    party_gstin: str | None
    matched_party_ledger: str | None
    party_match_confidence: float
    party_match_status: str
    suggested_base_ledger: str | None
    suggested_tax_ledgers: dict[str, str]
    ledger_mapping_status: str
    matched_stock_items: list[dict[str, Any]]
    taxable_amount: Decimal
    cgst_amount: Decimal
    sgst_amount: Decimal
    igst_amount: Decimal
    total_amount: Decimal
    tally_connection_id: uuid.UUID | None
    tally_voucher_id: uuid.UUID | None
    workflow_instance_id: uuid.UUID | None
    linked_order_id: uuid.UUID | None
    status: TradeTransactionStatus
    validation_warnings: list[dict[str, Any]]
    posting_result: dict[str, Any] | None
    created_at: datetime
    updated_at: datetime
    order_record: TradeOrderResponse | None = None
    eway_bill: EWayBillResponse | None = None


# --- Automated Excel Journal Preparation Schemas ---


class JournalColumnMapping(BaseModel):
    date: str | None = None
    reference: str | None = None
    description: str | None = None
    ledger: str | None = None
    debit: str | None = None
    credit: str | None = None
    amount: str | None = None
    dr_cr: str | None = None
    offset_ledger: str | None = None


class JournalMappingRuleCreate(BaseModel):
    rule_name: str = Field(min_length=2, max_length=128)
    match_field: str = Field(default="description", pattern="^(description|source_ledger|any)$")
    pattern: str = Field(min_length=1, max_length=255)
    is_regex: bool = False
    target_ledger_name: str = Field(min_length=1, max_length=255)
    priority: int = Field(default=100, ge=1, le=10000)


class JournalMappingRuleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    rule_name: str
    match_field: str
    pattern: str
    is_regex: bool
    target_ledger_name: str
    priority: int
    is_active: bool
    created_at: datetime


class JournalBatchConfigureRequest(BaseModel):
    selected_sheet: str | None = None
    header_row_index: int | None = Field(default=None, ge=0, le=50)
    column_mapping: JournalColumnMapping | None = None
    grouping_mode: str | None = Field(
        default=None, pattern="^(single_voucher|by_reference|per_row_with_offset)$"
    )
    default_offset_ledger: str | None = Field(default=None, max_length=255)
    tally_connection_id: uuid.UUID | None = None
    use_llm_suggestions: bool | None = None


class JournalRowMappingItem(BaseModel):
    row_id: uuid.UUID
    final_ledger: str | None = Field(default=None, max_length=255)
    offset_ledger: str | None = Field(default=None, max_length=255)
    is_excluded: bool | None = None


class JournalRowMappingsUpdateRequest(BaseModel):
    mappings: list[JournalRowMappingItem] = Field(min_length=1)


class JournalGenerateDraftsRequest(BaseModel):
    assigned_reviewer_id: uuid.UUID | None = None
    assigned_checker_id: uuid.UUID | None = None
    voucher_date_override: date | None = None
    narration_prefix: str | None = Field(default=None, max_length=120)


class JournalImportRowResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    batch_id: uuid.UUID
    row_number: int
    entry_date: date | None
    reference: str | None
    description: str | None
    raw_row: dict[str, Any]
    source_ledger_name: str | None
    dr_cr: str | None
    debit_amount: Decimal
    credit_amount: Decimal
    suggested_ledger: str | None
    suggestion_confidence: float
    suggestion_source: str
    llm_suggestion: dict[str, Any] | None
    final_ledger: str | None
    mapping_status: str
    offset_ledger: str | None
    is_duplicate: bool
    duplicate_of_row: int | None
    is_excluded: bool
    validation_issues: list[dict[str, Any]]
    is_valid: bool


class JournalDraftVoucherResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    batch_id: uuid.UUID
    tally_connection_id: uuid.UUID
    tally_voucher_id: uuid.UUID | None
    workflow_instance_id: uuid.UUID | None
    voucher_reference: str
    voucher_date: date
    narration: str | None
    debit_total: Decimal
    credit_total: Decimal
    entry_count: int
    status: JournalBatchStatus
    posting_result: dict[str, Any] | None
    created_at: datetime


class JournalImportBatchResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    company_id: uuid.UUID | None
    tally_connection_id: uuid.UUID | None
    filename: str
    available_sheets: list[str]
    selected_sheet: str | None
    header_row_index: int
    detected_columns: list[str]
    column_mapping: dict[str, Any]
    raw_preview_rows: list[list[Any]]
    grouping_mode: str
    default_offset_ledger: str | None
    use_llm_suggestions: bool
    debit_total: Decimal
    credit_total: Decimal
    total_rows: int
    valid_rows: int
    unmapped_rows: int
    error_rows: int
    duplicate_rows: int
    is_balanced: bool
    validation_report: dict[str, Any]
    status: JournalBatchStatus
    created_at: datetime
    updated_at: datetime
    rows: list[JournalImportRowResponse] = Field(default_factory=list)
    draft_vouchers: list[JournalDraftVoucherResponse] = Field(default_factory=list)


class TallyChartOfAccountsResponse(BaseModel):
    connection_id: uuid.UUID | None
    connection_name: str | None
    tally_company_name: str | None
    ledgers: list[dict[str, Any]]
    groups: list[dict[str, Any]]
    sync_job_id: uuid.UUID | None = None


class EmailMailboxConfigUpsert(BaseModel):
    is_enabled: bool = True
    auto_poll_enabled: bool = True
    imap_host: str = Field(default="imap.gmail.com", min_length=3, max_length=255)
    imap_port: int = Field(default=993, ge=1, le=65535)
    email_address: str = Field(min_length=3, max_length=320)
    app_password: str | None = Field(default=None, max_length=256)
    mailbox_folder: str = Field(default="INBOX", min_length=1, max_length=128)
    allowed_senders: list[str] = Field(default_factory=list)
    subject_filter: str | None = Field(default=None, max_length=200)
    mark_as_read: bool = False
    default_company_id: uuid.UUID | None = None
    default_tally_connection_id: uuid.UUID | None = None


class EmailMailboxConfigResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    is_enabled: bool
    auto_poll_enabled: bool
    imap_host: str
    imap_port: int
    email_address: str
    has_app_password: bool
    mailbox_folder: str
    allowed_senders: list[str]
    subject_filter: str | None
    mark_as_read: bool
    default_company_id: uuid.UUID | None
    default_tally_connection_id: uuid.UUID | None
    last_synced_uid: int | None
    last_synced_at: datetime | None
    last_sync_status: str | None
    last_sync_error: str | None
    last_sync_count: int
    created_at: datetime
    updated_at: datetime


class EmailMailboxSyncResult(BaseModel):
    emails_checked: int
    attachments_processed: int
    duplicates_skipped: int
    skipped_reasons: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    last_synced_uid: int | None = None
    created_transaction_ids: list[uuid.UUID] = Field(default_factory=list)
