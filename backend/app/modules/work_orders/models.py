"""SQLAlchemy models for Work-Order-to-Billing projects, activities, photos, & billing."""

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin


class WorkOrderProjectStatus(enum.StrEnum):
    """Lifecycle states of a Work-Order-to-Billing execution project."""

    PENDING_SALES_ORDER_REVIEW = "pending_sales_order_review"
    SALES_ORDER_REJECTED = "sales_order_rejected"
    IN_PROGRESS = "in_progress"
    MEASUREMENT_SUBMITTED = "measurement_submitted"
    READY_FOR_BILLING = "ready_for_billing"
    INVOICE_PENDING_APPROVAL = "invoice_pending_approval"
    BILLED = "billed"


class WorkOrderActivityStatus(enum.StrEnum):
    """Execution states for field activities assigned to employees."""

    PENDING = "pending"
    ASSIGNED = "assigned"
    IN_PROGRESS = "in_progress"
    BLOCKED = "blocked"
    COMPLETED = "completed"


class MeasurementSheetStatus(enum.StrEnum):
    """Approval states for measurement sheet revisions."""

    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    REJECTED = "rejected"


class WorkOrderBillingStatus(enum.StrEnum):
    """Approval & Tally posting states for work-order-derived sales invoices."""

    DRAFT = "draft"
    PENDING_REVIEWER = "pending_reviewer"
    PENDING_CHECKER = "pending_checker"
    APPROVED = "approved"
    POSTED = "posted"
    REJECTED = "rejected"
    FAILED = "failed"


class WorkOrderProject(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Master project created from an uploaded Work Order document."""

    __tablename__ = "work_order_projects"

    source_document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("documents.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    draft_sales_order_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("trade_orders.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    sales_order_workflow_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workflow_instances.id", ondelete="SET NULL"),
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

    work_order_number: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    work_order_date: Mapped[date] = mapped_column(Date, nullable=False)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    customer_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    customer_gstin: Mapped[str | None] = mapped_column(String(15), nullable=True)
    customer_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    customer_phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    scope_of_work: Mapped[str] = mapped_column(Text, nullable=False)
    payment_terms: Mapped[str | None] = mapped_column(String(128), nullable=True)

    line_items: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    total_contract_value: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    status: Mapped[WorkOrderProjectStatus] = mapped_column(
        Enum(WorkOrderProjectStatus, name="work_order_project_status", native_enum=False),
        nullable=False,
        default=WorkOrderProjectStatus.PENDING_SALES_ORDER_REVIEW,
        index=True,
    )


class WorkOrderActivity(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Executable checklist task generated after draft Sales Order human approval."""

    __tablename__ = "work_order_activities"

    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("work_order_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sequence_order: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    scope_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    unit: Mapped[str] = mapped_column(String(32), nullable=False, default="Nos")
    planned_quantity: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("1.0000")
    )
    completed_quantity: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    unit_price: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )

    assigned_employee_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    status: Mapped[WorkOrderActivityStatus] = mapped_column(
        Enum(WorkOrderActivityStatus, name="work_order_activity_status", native_enum=False),
        nullable=False,
        default=WorkOrderActivityStatus.PENDING,
        index=True,
    )
    remarks: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_reminded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class WorkOrderSitePhoto(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Site photograph evidence uploaded by field employees for an activity."""

    __tablename__ = "work_order_site_photos"

    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("work_order_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    activity_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("work_order_activities.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    uploaded_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(120), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_path: Mapped[str] = mapped_column(String(500), nullable=False)
    caption: Mapped[str | None] = mapped_column(String(300), nullable=True)


class WorkOrderMeasurementSheet(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Versioned measurement sheet aggregating verified quantities for customer billing."""

    __tablename__ = "work_order_measurement_sheets"

    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("work_order_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    revision_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    workflow_instance_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workflow_instances.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    submitted_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    approved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="SET NULL"),
        nullable=True,
    )
    line_measurements: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    taxable_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    gst_rate: Mapped[Decimal] = mapped_column(
        Numeric(8, 4), nullable=False, default=Decimal("18.0000")
    )
    gst_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    total_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[MeasurementSheetStatus] = mapped_column(
        Enum(MeasurementSheetStatus, name="measurement_sheet_status", native_enum=False),
        nullable=False,
        default=MeasurementSheetStatus.PENDING_APPROVAL,
        index=True,
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WorkOrderBillingRecord(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Generated sales invoice linked to an approved Measurement Sheet, Tally, and Aging."""

    __tablename__ = "work_order_billings"

    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("work_order_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    measurement_sheet_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("work_order_measurement_sheets.id", ondelete="RESTRICT"),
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
    aging_invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("aging_invoices.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    invoice_number: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    invoice_date: Mapped[date] = mapped_column(Date, nullable=False)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    taxable_amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    cgst_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    sgst_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    igst_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    total_amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    status: Mapped[WorkOrderBillingStatus] = mapped_column(
        Enum(WorkOrderBillingStatus, name="work_order_billing_status", native_enum=False),
        nullable=False,
        default=WorkOrderBillingStatus.PENDING_REVIEWER,
        index=True,
    )
    posting_result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
