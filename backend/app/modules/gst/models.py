"""SQLAlchemy models for versioned GST rules, return datasets, 6-way recon, ITC, and notices."""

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


class GstDatasetSource(enum.StrEnum):
    """Normalized source systems ingested for GST reconciliation."""

    TALLY_PURCHASE = "tally_purchase"
    TALLY_SALES = "tally_sales"
    GSTR1 = "gstr1"
    GSTR2B = "gstr2b"
    GSTR3B = "gstr3b"
    EWAY_BILL = "eway_bill"


class GstDocumentKind(enum.StrEnum):
    """Normalized GST accounting document nature."""

    INVOICE = "invoice"
    CREDIT_NOTE = "credit_note"
    DEBIT_NOTE = "debit_note"
    RETURN_SUMMARY = "return_summary"
    EWAY_BILL = "eway_bill"


class GstCheckCategory(enum.StrEnum):
    """Six core GST reconciliation & compliance check categories."""

    PURCHASE_VS_2B = "purchase_vs_2b"
    SALES_VS_1 = "sales_vs_1"
    GSTR1_VS_3B = "gstr1_vs_3b"
    GSTR1_VS_EWB = "gstr1_vs_ewb"
    ITC_ELIGIBILITY = "itc_eligibility"
    NOTICE_MANAGEMENT = "notice_management"


class GstDiscrepancyType(enum.StrEnum):
    """Granular reconciliation finding categories across every GST check."""

    MATCHED = "matched"
    MISSING_INVOICE = "missing_invoice"
    DUPLICATE_INVOICE = "duplicate_invoice"
    GSTIN_MISMATCH = "gstin_mismatch"
    TAXABLE_VALUE_DIFF = "taxable_value_diff"
    TAX_AMOUNT_DIFF = "tax_amount_diff"
    TAX_CLASSIFICATION_MISMATCH = "tax_classification_mismatch"
    UNMATCHED_RECORD = "unmatched_record"
    TIMING_DIFFERENCE = "timing_difference"
    ITC_BLOCKED = "itc_blocked"
    ITC_REVERSAL_REQUIRED = "itc_reversal_required"
    NOTICE_VARIANCE = "notice_variance"


class GstItcStatus(enum.StrEnum):
    """Deterministic ITC eligibility and reversal status."""

    ELIGIBLE = "eligible"
    INELIGIBLE_BLOCKED = "ineligible_blocked"
    DEFERRED_NOT_IN_2B = "deferred_not_in_2b"
    REVERSAL_REQUIRED = "reversal_required"
    PARTIAL_ELIGIBLE = "partial_eligible"
    NOT_APPLICABLE = "not_applicable"


class GstReviewStatus(enum.StrEnum):
    """Accountant human-review status (returns/claims/replies never auto-submit)."""

    PENDING_REVIEW = "pending_review"
    APPROVED = "approved"
    REJECTED = "rejected"


class GstNoticeStatus(enum.StrEnum):
    """Lifecycle states for uploaded GST notices and response working papers."""

    UPLOADED = "uploaded"
    EXTRACTED = "extracted"
    WORKING_PREPARED = "working_prepared"
    PENDING_REVIEW = "pending_review"
    APPROVED = "approved"
    REJECTED = "rejected"


class GstRule(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Versioned, effective-dated GST reconciliation, ITC, EWB, and notice SLA rules."""

    __tablename__ = "gst_rules"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "rule_code",
            "version",
            name="uq_gst_rule_org_code_ver",
        ),
    )

    rule_code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    rule_category: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    effective_to: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    parameters: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    superseded_by_rule_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("gst_rules.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="SET NULL"),
        nullable=True,
    )


class GstReturnRecord(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Normalized record from Tally Purchase/Sales, GSTR-1/2B/3B API/uploads, or E-Way Bills."""

    __tablename__ = "gst_return_records"

    company_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("companies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    tally_voucher_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tally_vouchers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    source_type: Mapped[GstDatasetSource] = mapped_column(
        Enum(GstDatasetSource, name="gst_dataset_source", native_enum=False),
        nullable=False,
        index=True,
    )
    doc_kind: Mapped[GstDocumentKind] = mapped_column(
        Enum(GstDocumentKind, name="gst_document_kind", native_enum=False),
        nullable=False,
        default=GstDocumentKind.INVOICE,
        index=True,
    )
    ingestion_method: Mapped[str] = mapped_column(String(32), nullable=False, default="api")
    return_period: Mapped[str] = mapped_column(String(7), nullable=False, index=True)
    external_key: Mapped[str] = mapped_column(String(200), nullable=False, index=True)

    invoice_number: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    normalized_invoice_number: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    invoice_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    party_name: Mapped[str] = mapped_column(
        String(255), nullable=False, default="Unspecified Party"
    )
    party_gstin: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)
    own_gstin: Mapped[str | None] = mapped_column(String(20), nullable=True)
    place_of_supply: Mapped[str | None] = mapped_column(String(64), nullable=True)
    supply_type: Mapped[str] = mapped_column(String(24), nullable=False, default="B2B")
    tax_classification: Mapped[str] = mapped_column(String(24), nullable=False, default="intra")

    taxable_value: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    igst_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    cgst_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    sgst_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    cess_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    total_tax_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    invoice_total: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )

    hsn_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    ewb_number: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    ewb_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    is_rcm: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    itc_available_flag: Mapped[str | None] = mapped_column(String(8), nullable=True)
    supplier_filed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_goods_supply: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    payment_days_elapsed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    expense_category: Mapped[str | None] = mapped_column(String(255), nullable=True)
    raw_payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class GstReconciliationRun(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Executed 6-category GST reconciliation batch requiring accountant sign-off."""

    __tablename__ = "gst_recon_runs"

    company_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("companies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    return_period: Mapped[str] = mapped_column(String(7), nullable=False, index=True)
    as_of_date: Mapped[date] = mapped_column(Date, nullable=False)
    executed_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )

    total_items_checked: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matched_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    exception_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    match_accuracy_percent: Mapped[Decimal] = mapped_column(
        Numeric(6, 2), nullable=False, default=Decimal("0.00")
    )

    total_itc_claimed_books: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    total_itc_eligible: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    total_itc_ineligible: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    total_itc_reversal_required: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    total_tax_variance: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )

    summary_metrics: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    rule_versions_used: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)

    review_status: Mapped[GstReviewStatus] = mapped_column(
        Enum(GstReviewStatus, name="gst_review_status", native_enum=False),
        nullable=False,
        default=GstReviewStatus.PENDING_REVIEW,
        index=True,
    )
    reviewed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="SET NULL"),
        nullable=True,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class GstReconciliationItem(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Single finding or matched comparison inside one of the 6 GST reconciliation checks."""

    __tablename__ = "gst_recon_items"

    run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("gst_recon_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    check_category: Mapped[GstCheckCategory] = mapped_column(
        Enum(GstCheckCategory, name="gst_check_category", native_enum=False),
        nullable=False,
        index=True,
    )
    discrepancy_type: Mapped[GstDiscrepancyType] = mapped_column(
        Enum(GstDiscrepancyType, name="gst_discrepancy_type", native_enum=False),
        nullable=False,
        index=True,
    )
    discrepancy_flags: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)

    primary_record_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("gst_return_records.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    counterparty_record_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("gst_return_records.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    invoice_number: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    invoice_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    return_period: Mapped[str] = mapped_column(String(7), nullable=False, index=True)
    counterparty_return_period: Mapped[str | None] = mapped_column(String(7), nullable=True)
    is_timing_difference: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_credit_note: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    party_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    book_gstin: Mapped[str | None] = mapped_column(String(20), nullable=True)
    portal_gstin: Mapped[str | None] = mapped_column(String(20), nullable=True)

    book_taxable_value: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    portal_taxable_value: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    taxable_variance: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )

    book_tax_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    portal_tax_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    tax_variance: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )

    book_tax_classification: Mapped[str | None] = mapped_column(String(24), nullable=True)
    portal_tax_classification: Mapped[str | None] = mapped_column(String(24), nullable=True)

    itc_status: Mapped[GstItcStatus] = mapped_column(
        Enum(GstItcStatus, name="gst_itc_status", native_enum=False),
        nullable=False,
        default=GstItcStatus.NOT_APPLICABLE,
        index=True,
    )
    eligible_itc_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    ineligible_itc_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    itc_reversal_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )

    supporting_calculation: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    accountant_decision: Mapped[GstReviewStatus] = mapped_column(
        Enum(GstReviewStatus, name="gst_review_status", native_enum=False),
        nullable=False,
        default=GstReviewStatus.PENDING_REVIEW,
    )
    accountant_notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class GstNoticeRecord(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Uploaded GST notice with extraction, cross-check discrepancies, deadline, & approval."""

    __tablename__ = "gst_notices"

    source_document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("documents.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    reconciliation_run_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("gst_recon_runs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    uploaded_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )

    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    notice_number: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    notice_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    section_invoked: Mapped[str | None] = mapped_column(String(128), nullable=True)
    gstin: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)
    tax_period: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    issue_date: Mapped[date] = mapped_column(Date, nullable=False)
    response_due_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)

    demanded_tax_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    demanded_interest_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )
    demanded_penalty_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0.0000")
    )

    extracted_details: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    discrepancy_summary: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    supporting_working_papers: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )

    status: Mapped[GstNoticeStatus] = mapped_column(
        Enum(GstNoticeStatus, name="gst_notice_status", native_enum=False),
        nullable=False,
        default=GstNoticeStatus.EXTRACTED,
        index=True,
    )
    reviewed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="SET NULL"),
        nullable=True,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
