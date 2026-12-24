"""Pydantic v2 request and response schemas for TDS rules, monitoring, reporting, and reminders."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.accounting.models import IngestionChannelType
from app.modules.tds.models import (
    TdsDeductionStatus,
    TdsPaymentStatus,
    TdsReminderStatus,
    TdsVerificationStatus,
)


class TdsRuleCreate(BaseModel):
    rule_code: str = Field(min_length=2, max_length=64)
    section_code: str = Field(min_length=2, max_length=16)
    title: str = Field(min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    effective_from: date
    effective_to: date | None = None
    rate_percent: Decimal = Field(ge=Decimal("0"), le=Decimal("100"))
    higher_rate_no_pan_percent: Decimal | None = Field(
        default=Decimal("20.0000"), ge=Decimal("0"), le=Decimal("100")
    )
    single_transaction_threshold: Decimal = Field(default=Decimal("0.0000"), ge=Decimal("0"))
    annual_cumulative_threshold: Decimal = Field(default=Decimal("0.0000"), ge=Decimal("0"))
    due_day_of_next_month: int = Field(default=7, ge=1, le=28)
    march_due_day: int = Field(default=30, ge=1, le=30)
    conditions: dict[str, Any] = Field(default_factory=dict)


class TdsRuleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    rule_code: str
    section_code: str
    version: int
    title: str
    description: str | None
    effective_from: date
    effective_to: date | None
    rate_percent: Decimal
    higher_rate_no_pan_percent: Decimal | None
    single_transaction_threshold: Decimal
    annual_cumulative_threshold: Decimal
    due_day_of_next_month: int
    march_due_day: int
    conditions: dict[str, Any]
    is_active: bool
    superseded_by_rule_id: uuid.UUID | None
    created_at: datetime


class TdsSyncRequest(BaseModel):
    tally_connection_id: uuid.UUID | None = None
    refresh_from_tally: bool = False
    period_month: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}$")


class TdsInvoiceEntryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    monthly_summary_id: uuid.UUID | None
    tally_voucher_id: uuid.UUID
    tds_rule_id: uuid.UUID | None
    invoice_number: str
    invoice_date: date
    period_month: str
    financial_year: str
    party_name: str
    party_pan: str | None
    payee_type: str
    expense_ledger_name: str | None
    matched_section_code: str | None
    matched_rule_code: str | None
    matched_rule_version: int | None
    gross_amount: Decimal
    gst_excluded_amount: Decimal
    taxable_base_amount: Decimal
    applicable_rate_percent: Decimal
    threshold_reason: str | None
    computed_tds_amount: Decimal
    tally_deducted_tds_amount: Decimal
    tally_tds_ledger_name: str | None
    variance_amount: Decimal
    deduction_status: TdsDeductionStatus
    is_duplicate: bool
    duplicate_of_entry_id: uuid.UUID | None
    duplicate_reason: str | None
    payment_due_date: date
    verification_status: TdsVerificationStatus
    verified_by_user_id: uuid.UUID | None
    verified_at: datetime | None
    verification_notes: str | None


class TdsSectionBreakdownItem(BaseModel):
    section_code: str
    invoice_count: int
    taxable_base_amount: Decimal
    computed_tds_amount: Decimal
    tally_deducted_tds_amount: Decimal
    shortfall_amount: Decimal
    missing_tds_count: int


class TdsMonthlySummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    financial_year: str
    period_month: str
    payment_due_date: date
    total_invoices_scanned: int
    invoices_with_tds: int
    invoices_missing_tds: int
    duplicate_invoices_count: int
    total_taxable_base: Decimal
    total_computed_tds: Decimal
    total_tally_deducted_tds: Decimal
    total_shortfall_tds: Decimal
    total_paid_tds: Decimal
    section_breakdown: list[dict[str, Any]]
    verification_status: TdsVerificationStatus
    verified_by_user_id: uuid.UUID | None
    verified_at: datetime | None
    verification_notes: str | None
    payment_status: TdsPaymentStatus
    payment_recorded_in_tally: bool
    matched_tally_payment_voucher_id: uuid.UUID | None
    challan_number: str | None
    bsr_code: str | None
    payment_date: date | None
    paid_confirmed_by_user_id: uuid.UUID | None
    paid_confirmed_at: datetime | None


class TdsVerifyRequest(BaseModel):
    approve: bool = True
    notes: str | None = Field(default=None, max_length=2000)
    acknowledge_missing_tds: bool = False


class TdsEntryVerifyRequest(BaseModel):
    approve: bool = True
    notes: str | None = Field(default=None, max_length=2000)


class TdsMarkPaidRequest(BaseModel):
    challan_number: str | None = Field(default=None, max_length=64)
    bsr_code: str | None = Field(default=None, max_length=32)
    payment_date: date | None = None
    paid_amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    tally_payment_voucher_id: uuid.UUID | None = None
    require_tally_payment_match: bool = True


class TdsReminderCreate(BaseModel):
    monthly_summary_id: uuid.UUID
    channel: IngestionChannelType
    recipient: str = Field(min_length=3, max_length=320)
    reminder_kind: Literal["upcoming", "due_today", "overdue"] = "upcoming"
    scheduled_for: datetime | None = None


class TdsReminderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    monthly_summary_id: uuid.UUID
    channel: IngestionChannelType
    recipient: str
    reminder_kind: str
    scheduled_for: datetime
    dedup_key: str
    status: TdsReminderStatus
    sent_at: datetime | None
    stopped_reason: str | None


class TdsProcessRemindersResponse(BaseModel):
    processed_count: int
    sent_count: int
    stopped_paid_count: int
    reminders: list[TdsReminderResponse]


class TdsDashboardResponse(BaseModel):
    as_of_date: date
    queued_sync_job_ids: list[uuid.UUID] = Field(default_factory=list)
    active_rules_count: int
    total_entries: int
    invoices_with_tds_count: int
    invoices_missing_tds_count: int
    duplicate_invoices_count: int
    total_computed_tds: Decimal
    total_tally_deducted_tds: Decimal
    total_shortfall_tds: Decimal
    monthly_summaries: list[TdsMonthlySummaryResponse]
    invoices: list[TdsInvoiceEntryResponse]
    reminders: list[TdsReminderResponse]
