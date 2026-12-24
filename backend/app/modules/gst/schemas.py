"""Pydantic v2 request and response schemas for GST reconciliation, ITC, rules, and notices."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.modules.gst.models import (
    GstCheckCategory,
    GstDatasetSource,
    GstDiscrepancyType,
    GstDocumentKind,
    GstItcStatus,
    GstNoticeStatus,
    GstReviewStatus,
)


class GstRuleCreate(BaseModel):
    rule_code: str = Field(min_length=2, max_length=64)
    rule_category: str = Field(min_length=2, max_length=48)
    title: str = Field(min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    effective_from: date
    effective_to: date | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)


class GstRuleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    rule_code: str
    rule_category: str
    version: int
    title: str
    description: str | None
    effective_from: date
    effective_to: date | None
    parameters: dict[str, Any]
    is_active: bool
    superseded_by_rule_id: uuid.UUID | None
    created_at: datetime


class GstDatasetRowInput(BaseModel):
    doc_kind: GstDocumentKind = GstDocumentKind.INVOICE
    return_period: str = Field(pattern=r"^\d{4}-\d{2}$")
    invoice_number: str = Field(min_length=1, max_length=128)
    invoice_date: date
    party_name: str = Field(default="Unspecified Party", max_length=255)
    party_gstin: str | None = Field(default=None, max_length=20)
    own_gstin: str | None = Field(default=None, max_length=20)
    place_of_supply: str | None = Field(default=None, max_length=64)
    supply_type: str = Field(default="B2B", max_length=24)
    taxable_value: Decimal = Field(default=Decimal("0.00"))
    igst_amount: Decimal = Field(default=Decimal("0.00"))
    cgst_amount: Decimal = Field(default=Decimal("0.00"))
    sgst_amount: Decimal = Field(default=Decimal("0.00"))
    cess_amount: Decimal = Field(default=Decimal("0.00"))
    hsn_code: str | None = Field(default=None, max_length=16)
    ewb_number: str | None = Field(default=None, max_length=64)
    ewb_status: str | None = Field(default=None, max_length=24)
    is_rcm: bool = False
    itc_available_flag: str | None = Field(default="Y", max_length=8)
    supplier_filed: bool = True
    is_goods_supply: bool = True
    payment_days_elapsed: int = 0
    expense_category: str | None = Field(default=None, max_length=255)


class GstDatasetIngestRequest(BaseModel):
    source_type: GstDatasetSource
    return_period: str = Field(pattern=r"^\d{4}-\d{2}$")
    replace_period_source: bool = False
    records: list[GstDatasetRowInput] = Field(min_length=1)


class GstApiFetchRequest(BaseModel):
    return_period: str = Field(pattern=r"^\d{4}-\d{2}$")
    gstin: str | None = Field(default=None, max_length=20)
    sources: list[GstDatasetSource] = Field(
        default_factory=lambda: [
            GstDatasetSource.GSTR1,
            GstDatasetSource.GSTR2B,
            GstDatasetSource.GSTR3B,
            GstDatasetSource.EWAY_BILL,
        ]
    )


class GstReturnRecordResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source_type: GstDatasetSource
    doc_kind: GstDocumentKind
    ingestion_method: str
    return_period: str
    invoice_number: str
    invoice_date: date
    party_name: str
    party_gstin: str | None
    own_gstin: str | None
    tax_classification: str
    taxable_value: Decimal
    igst_amount: Decimal
    cgst_amount: Decimal
    sgst_amount: Decimal
    cess_amount: Decimal
    total_tax_amount: Decimal
    invoice_total: Decimal
    hsn_code: str | None
    ewb_number: str | None
    itc_available_flag: str | None
    supplier_filed: bool


class GstRunExecuteRequest(BaseModel):
    return_period: str = Field(pattern=r"^\d{4}-\d{2}$")
    as_of_date: date | None = None
    sync_from_tally: bool = True
    tally_connection_id: uuid.UUID | None = None
    own_gstin: str | None = Field(default=None, max_length=20)


class GstReviewRequest(BaseModel):
    approve: bool = True
    notes: str | None = Field(default=None, max_length=2000)


class GstReconItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    run_id: uuid.UUID
    check_category: GstCheckCategory
    discrepancy_type: GstDiscrepancyType
    discrepancy_flags: list[str]
    invoice_number: str
    invoice_date: date | None
    return_period: str
    counterparty_return_period: str | None
    is_timing_difference: bool
    is_credit_note: bool
    party_name: str | None
    book_gstin: str | None
    portal_gstin: str | None
    book_taxable_value: Decimal
    portal_taxable_value: Decimal
    taxable_variance: Decimal
    book_tax_amount: Decimal
    portal_tax_amount: Decimal
    tax_variance: Decimal
    book_tax_classification: str | None
    portal_tax_classification: str | None
    itc_status: GstItcStatus
    eligible_itc_amount: Decimal
    ineligible_itc_amount: Decimal
    itc_reversal_amount: Decimal
    supporting_calculation: dict[str, Any]
    explanation: str
    accountant_decision: GstReviewStatus
    accountant_notes: str | None


class GstReconRunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    return_period: str
    as_of_date: date
    total_items_checked: int
    matched_count: int
    exception_count: int
    match_accuracy_percent: Decimal
    total_itc_claimed_books: Decimal
    total_itc_eligible: Decimal
    total_itc_ineligible: Decimal
    total_itc_reversal_required: Decimal
    total_tax_variance: Decimal
    summary_metrics: dict[str, Any]
    rule_versions_used: dict[str, Any]
    review_status: GstReviewStatus
    reviewed_by_user_id: uuid.UUID | None
    reviewed_at: datetime | None
    review_notes: str | None
    created_at: datetime


class GstNoticeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    reconciliation_run_id: uuid.UUID | None
    filename: str
    notice_number: str
    notice_type: str
    section_invoked: str | None
    gstin: str | None
    tax_period: str | None
    issue_date: date
    response_due_date: date
    demanded_tax_amount: Decimal
    demanded_interest_amount: Decimal
    demanded_penalty_amount: Decimal
    extracted_details: dict[str, Any]
    discrepancy_summary: list[dict[str, Any]]
    supporting_working_papers: dict[str, Any]
    status: GstNoticeStatus
    reviewed_by_user_id: uuid.UUID | None
    reviewed_at: datetime | None
    review_notes: str | None
    created_at: datetime


class GstAccuracyCategoryMetric(BaseModel):
    check_category: GstCheckCategory
    total_checked: int
    matched_count: int
    exception_count: int
    match_accuracy_percent: Decimal
    missing_count: int
    duplicate_count: int
    gstin_mismatch_count: int
    taxable_diff_count: int
    tax_diff_count: int
    classification_mismatch_count: int
    unmatched_count: int
    timing_difference_count: int
    total_tax_variance: Decimal


class GstAccuracyReportResponse(BaseModel):
    run: GstReconRunResponse
    categories: list[GstAccuracyCategoryMetric]
    itc_summary: dict[str, Any]
    non_auto_submission_notice: str = (
        "Returns, ITC claims, and GST notice replies are NEVER auto-submitted; "
        "accountant review and portal filing remain manual."
    )


class GstDashboardResponse(BaseModel):
    active_rules_count: int
    dataset_counts: dict[str, int]
    latest_run: GstReconRunResponse | None
    runs: list[GstReconRunResponse]
    items: list[GstReconItemResponse]
    notices: list[GstNoticeResponse]
