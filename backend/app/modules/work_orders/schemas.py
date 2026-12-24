"""Pydantic schemas for Work-Order-to-Billing projects, activities, measurements, and billing."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.modules.accounting.models import IngestionChannelType
from app.modules.reporting.schemas import AgingInvoiceItem, PaymentReminderResponse
from app.modules.work_orders.models import (
    MeasurementSheetStatus,
    WorkOrderActivityStatus,
    WorkOrderBillingStatus,
    WorkOrderProjectStatus,
)


class SalesOrderReviewRequest(BaseModel):
    approve: bool
    comment: str | None = Field(default=None, max_length=500)
    reason: str | None = Field(default=None, max_length=500)
    default_activity_due_days: int = Field(default=7, ge=0, le=365)


class ActivityAssignRequest(BaseModel):
    employee_user_id: uuid.UUID
    due_date: date | None = None
    notes: str | None = Field(default=None, max_length=300)


class ActivityProgressUpdateRequest(BaseModel):
    status: WorkOrderActivityStatus | None = None
    completed_quantity: Decimal | None = Field(default=None, ge=Decimal("0"))
    remarks: str | None = Field(default=None, max_length=1000)


class PendingTaskReminderRequest(BaseModel):
    as_of_date: date | None = None
    include_upcoming: bool = False


class PendingTaskReminderResponse(BaseModel):
    reminded_count: int
    skipped_duplicate_count: int
    reminded_activity_ids: list[uuid.UUID]


class MeasurementLineOverride(BaseModel):
    activity_id: uuid.UUID
    measured_quantity: Decimal = Field(ge=Decimal("0"))


class MeasurementSheetCreateRequest(BaseModel):
    lines: list[MeasurementLineOverride] | None = None
    gst_rate: Decimal = Field(default=Decimal("18.00"), ge=Decimal("0"), le=Decimal("28"))
    notes: str | None = Field(default=None, max_length=1000)


class MeasurementDecisionRequest(BaseModel):
    approve: bool
    comment: str | None = Field(default=None, max_length=500)
    reason: str | None = Field(default=None, max_length=500)


class GenerateBillingInvoiceRequest(BaseModel):
    invoice_number: str | None = Field(default=None, max_length=128)
    invoice_date: date | None = None
    customer_ledger_name: str | None = Field(default=None, max_length=255)
    sales_ledger_name: str | None = Field(default=None, max_length=255)
    intra_state: bool = True
    assigned_reviewer_id: uuid.UUID | None = None
    assigned_checker_id: uuid.UUID | None = None


class BillingDecisionRequest(BaseModel):
    comment: str | None = Field(default=None, max_length=500)
    reason: str | None = Field(default=None, max_length=500)


class ScheduleBillingReminderRequest(BaseModel):
    channel: IngestionChannelType
    recipient: str = Field(min_length=3, max_length=320)
    reminder_kind: str = Field(default="upcoming", pattern="^(upcoming|overdue)$")
    scheduled_for: datetime | None = None


class WorkOrderSitePhotoResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    project_id: uuid.UUID
    activity_id: uuid.UUID
    uploaded_by_user_id: uuid.UUID
    filename: str
    content_type: str
    file_size_bytes: int
    caption: str | None
    created_at: datetime


class WorkOrderActivityResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    project_id: uuid.UUID
    sequence_order: int
    title: str
    scope_description: str | None
    unit: str
    planned_quantity: Decimal
    completed_quantity: Decimal
    unit_price: Decimal
    assigned_employee_id: uuid.UUID | None
    due_date: date | None
    status: WorkOrderActivityStatus
    remarks: str | None
    last_reminded_at: datetime | None
    photos: list[WorkOrderSitePhotoResponse] = Field(default_factory=list)


class WorkOrderMeasurementResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    project_id: uuid.UUID
    revision_number: int
    workflow_instance_id: uuid.UUID | None
    submitted_by_user_id: uuid.UUID
    approved_by_user_id: uuid.UUID | None
    line_measurements: list[dict[str, Any]]
    taxable_amount: Decimal
    gst_rate: Decimal
    gst_amount: Decimal
    total_amount: Decimal
    notes: str | None
    rejection_reason: str | None
    status: MeasurementSheetStatus
    approved_at: datetime | None
    created_at: datetime


class WorkOrderBillingResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    project_id: uuid.UUID
    measurement_sheet_id: uuid.UUID
    tally_voucher_id: uuid.UUID | None
    workflow_instance_id: uuid.UUID | None
    aging_invoice_id: uuid.UUID | None
    invoice_number: str
    invoice_date: date
    due_date: date
    taxable_amount: Decimal
    cgst_amount: Decimal
    sgst_amount: Decimal
    igst_amount: Decimal
    total_amount: Decimal
    status: WorkOrderBillingStatus
    posting_result: dict[str, Any] | None
    created_at: datetime
    receivable_aging: AgingInvoiceItem | None = None


class WorkOrderProjectResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    source_document_id: uuid.UUID
    draft_sales_order_id: uuid.UUID | None
    sales_order_workflow_id: uuid.UUID | None
    tally_connection_id: uuid.UUID | None
    work_order_number: str
    work_order_date: date
    due_date: date | None
    customer_name: str
    customer_gstin: str | None
    customer_email: str | None
    customer_phone: str | None
    scope_of_work: str
    payment_terms: str | None
    line_items: list[dict[str, Any]]
    total_contract_value: Decimal
    status: WorkOrderProjectStatus
    created_at: datetime
    updated_at: datetime
    completion_percentage: float = 0.0
    activities: list[WorkOrderActivityResponse] = Field(default_factory=list)
    measurement_sheets: list[WorkOrderMeasurementResponse] = Field(default_factory=list)
    billings: list[WorkOrderBillingResponse] = Field(default_factory=list)


class ManagerOverviewResponse(BaseModel):
    total_projects: int
    pending_sales_order_reviews: int
    active_projects: int
    pending_activities: int
    pending_measurements: int
    billed_value_total: Decimal
    projects: list[WorkOrderProjectResponse]


class WorkOrderReminderScheduleResult(BaseModel):
    billing_id: uuid.UUID
    reminder: PaymentReminderResponse
