"""Pydantic schemas for Receivables/Payables Aging reports, reminders, and statements."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.modules.accounting.models import IngestionChannelType
from app.modules.reporting.models import AgingBucket, AgingSide, ReminderStatus


class AgingSyncRequest(BaseModel):
    tally_connection_id: uuid.UUID | None = None
    refresh_from_tally: bool = False


class AgingInvoiceItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    side: AgingSide
    party_name: str
    invoice_number: str
    invoice_date: date
    payment_terms_text: str
    payment_terms_days: int
    due_date: date
    original_amount: Decimal
    paid_amount: Decimal
    outstanding_amount: Decimal
    status: str
    overdue_days: int = 0
    days_until_due: int = 0
    aging_bucket: AgingBucket = AgingBucket.NOT_DUE


class AgingPartySummary(BaseModel):
    party_name: str
    side: AgingSide
    invoice_count: int
    original_total: Decimal
    paid_total: Decimal
    not_due: Decimal
    days_0_30: Decimal
    days_31_60: Decimal
    days_61_90: Decimal
    above_90: Decimal
    total_outstanding: Decimal


class AgingBucketTotals(BaseModel):
    not_due: Decimal = Decimal("0.0000")
    days_0_30: Decimal = Decimal("0.0000")
    days_31_60: Decimal = Decimal("0.0000")
    days_61_90: Decimal = Decimal("0.0000")
    above_90: Decimal = Decimal("0.0000")
    total_outstanding: Decimal = Decimal("0.0000")


class AgingPaymentItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    side: AgingSide
    party_name: str
    voucher_reference: str
    payment_date: date
    amount: Decimal
    allocated_invoice_numbers: list[str]
    narration: str | None


class AgingAlertItem(BaseModel):
    aging_invoice_id: uuid.UUID
    side: AgingSide
    party_name: str
    invoice_number: str
    due_date: date
    outstanding_amount: Decimal
    overdue_days: int
    days_until_due: int
    aging_bucket: AgingBucket
    alert_type: str
    severity: str


class PaymentReminderScheduleCreate(BaseModel):
    aging_invoice_id: uuid.UUID
    channel: IngestionChannelType
    recipient: str = Field(min_length=3, max_length=320)
    reminder_kind: str = Field(default="overdue", pattern="^(upcoming|overdue)$")
    scheduled_for: datetime | None = None


class PaymentReminderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    aging_invoice_id: uuid.UUID
    channel: IngestionChannelType
    recipient: str
    reminder_kind: str
    scheduled_for: datetime
    dedup_key: str
    status: ReminderStatus
    sent_at: datetime | None
    stopped_reason: str | None
    delivery_payload: dict[str, Any] | None
    created_at: datetime


class ProcessRemindersResponse(BaseModel):
    processed_count: int
    sent_count: int
    stopped_paid_count: int
    reminders: list[PaymentReminderResponse]


class AgingDashboardResponse(BaseModel):
    as_of_date: date
    receivable_summary: AgingBucketTotals
    payable_summary: AgingBucketTotals
    customer_aging: list[AgingPartySummary]
    vendor_aging: list[AgingPartySummary]
    outstanding_receivables: list[AgingInvoiceItem]
    outstanding_payables: list[AgingInvoiceItem]
    payment_history: list[AgingPaymentItem]
    upcoming_alerts: list[AgingAlertItem]
    overdue_alerts: list[AgingAlertItem]
    scheduled_reminders: list[PaymentReminderResponse]
    queued_sync_job_ids: list[uuid.UUID] = Field(default_factory=list)
