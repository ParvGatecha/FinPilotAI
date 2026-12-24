"""Pydantic schemas for structured document intelligence, evidence, review, and approval."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.financial import to_decimal
from app.modules.documents.models import DocumentPipelineStage, DocumentStatus, DocumentType


class PartyInfo(BaseModel):
    name: str | None = None
    gstin: str | None = None
    pan: str | None = None
    address: str | None = None
    email: str | None = None
    phone: str | None = None


class ExtractedLineItem(BaseModel):
    description: str
    hsn_sac: str | None = None
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    taxable_amount: Decimal | None = None
    cgst_rate: Decimal | None = None
    cgst_amount: Decimal | None = None
    sgst_rate: Decimal | None = None
    sgst_amount: Decimal | None = None
    igst_rate: Decimal | None = None
    igst_amount: Decimal | None = None
    line_total: Decimal | None = None

    @field_validator(
        "quantity",
        "unit_price",
        "taxable_amount",
        "cgst_rate",
        "cgst_amount",
        "sgst_rate",
        "sgst_amount",
        "igst_rate",
        "igst_amount",
        "line_total",
        mode="before",
    )
    @classmethod
    def coerce_decimal(cls, value: Any) -> Decimal | None:
        if value is None or value == "":
            return None
        if isinstance(value, float):
            value = str(value)
        return to_decimal(value)


class ExtractedDocumentData(BaseModel):
    """Canonical structured accounting payload extracted from a business document."""

    document_number: str | None = None
    document_date: date | None = None
    supplier: PartyInfo = Field(default_factory=PartyInfo)
    customer: PartyInfo = Field(default_factory=PartyInfo)
    gstin: str | None = None
    pan: str | None = None
    billing_address: str | None = None
    shipping_address: str | None = None
    line_items: list[ExtractedLineItem] = Field(default_factory=list)
    taxable_amount: Decimal | None = None
    cgst_amount: Decimal | None = None
    sgst_amount: Decimal | None = None
    igst_amount: Decimal | None = None
    total_amount: Decimal | None = None
    payment_terms: str | None = None
    due_date: date | None = None

    @field_validator(
        "taxable_amount",
        "cgst_amount",
        "sgst_amount",
        "igst_amount",
        "total_amount",
        mode="before",
    )
    @classmethod
    def coerce_money(cls, value: Any) -> Decimal | None:
        if value is None or value == "":
            return None
        if isinstance(value, float):
            value = str(value)
        return to_decimal(value)


class FieldEvidence(BaseModel):
    value: Any = None
    confidence: float = Field(ge=0.0, le=1.0, default=0.0)
    source: Literal["pdf_text", "ocr", "llm", "derived", "human", "missing"] = "missing"
    page: int | None = None
    snippet: str | None = None
    bbox: list[float] | None = None
    needs_review: bool = False
    reason: str | None = None


class DeterministicTotals(BaseModel):
    line_taxable_sum: Decimal = Decimal("0.00")
    cgst_amount: Decimal = Decimal("0.00")
    sgst_amount: Decimal = Decimal("0.00")
    igst_amount: Decimal = Decimal("0.00")
    total_tax_amount: Decimal = Decimal("0.00")
    computed_total: Decimal = Decimal("0.00")
    extracted_total: Decimal | None = None
    arithmetic_discrepancy: Decimal = Decimal("0.00")
    has_discrepancy: bool = False


class ValidationIssue(BaseModel):
    code: str
    severity: Literal["error", "warning"]
    field: str | None = None
    message: str


class DocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    company_id: uuid.UUID | None
    filename: str
    content_type: str
    file_size_bytes: int
    file_sha256: str
    document_type: DocumentType
    classification_confidence: float
    pipeline_stage: DocumentPipelineStage
    status: DocumentStatus
    ocr_used: bool
    page_count: int
    image_quality_score: float | None
    extracted_text: str | None
    extracted_data: dict[str, Any] | None
    computed_totals: dict[str, Any] | None
    field_evidence: dict[str, Any] | None
    validation_errors: list[dict[str, Any]]
    overall_confidence: float
    is_duplicate: bool
    duplicate_of_document_id: uuid.UUID | None
    approval_request_id: uuid.UUID | None
    reviewed_by_user_id: uuid.UUID | None
    reviewed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class DocumentCorrectionRequest(BaseModel):
    document_type: DocumentType | None = None
    extracted_data: ExtractedDocumentData
    review_notes: str | None = Field(default=None, max_length=500)


class DocumentApprovalRequest(BaseModel):
    approve: bool
    notes: str | None = Field(default=None, max_length=500)
    allow_duplicate_override: bool = False


class DocumentDeleteResponse(BaseModel):
    deleted: bool = True
    document_id: uuid.UUID
    filename: str
