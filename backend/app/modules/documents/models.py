"""Database models for AI-powered multi-tenant document intelligence."""

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin


class DocumentType(enum.StrEnum):
    """Supported business document classifications."""

    SALES_INVOICE = "sales_invoice"
    PURCHASE_INVOICE = "purchase_invoice"
    PURCHASE_ORDER = "purchase_order"
    SALES_ORDER = "sales_order"
    DEBIT_NOTE = "debit_note"
    CREDIT_NOTE = "credit_note"
    E_WAY_BILL = "e_way_bill"
    BANK_STATEMENT = "bank_statement"
    WORK_ORDER = "work_order"
    EXPENSE_RECEIPT = "expense_receipt"
    UNKNOWN = "unknown"


class DocumentPipelineStage(enum.StrEnum):
    """Ordered stages in the document intelligence pipeline."""

    UPLOADED = "document_upload"
    FILE_VALIDATION = "file_validation"
    PDF_IMAGE_PROCESSING = "pdf_image_processing"
    OCR = "ocr"
    CLASSIFICATION = "document_classification"
    EXTRACTION = "structured_data_extraction"
    SCHEMA_VALIDATION = "schema_validation"
    BUSINESS_RULE_VALIDATION = "business_rule_validation"
    HUMAN_REVIEW = "human_review"
    APPROVAL = "approval"


class DocumentStatus(enum.StrEnum):
    """Review and approval lifecycle status for ingested documents."""

    UPLOADED = "uploaded"
    PROCESSING = "processing"
    NEEDS_REVIEW = "needs_review"
    VALIDATED = "validated"
    APPROVED = "approved"
    REJECTED = "rejected"
    FAILED = "failed"


class DocumentRecord(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Ingested business document with extracted structured payload, evidence, and approval link."""

    __tablename__ = "documents"

    company_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("companies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    uploaded_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(120), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    storage_path: Mapped[str] = mapped_column(String(500), nullable=False)

    document_type: Mapped[DocumentType] = mapped_column(
        Enum(DocumentType, name="document_type", native_enum=False),
        nullable=False,
        default=DocumentType.UNKNOWN,
        index=True,
    )
    classification_confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    pipeline_stage: Mapped[DocumentPipelineStage] = mapped_column(
        Enum(DocumentPipelineStage, name="document_pipeline_stage", native_enum=False),
        nullable=False,
        default=DocumentPipelineStage.UPLOADED,
    )
    status: Mapped[DocumentStatus] = mapped_column(
        Enum(DocumentStatus, name="document_status", native_enum=False),
        nullable=False,
        default=DocumentStatus.UPLOADED,
        index=True,
    )

    ocr_used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    page_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    image_quality_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    extracted_text: Mapped[str | None] = mapped_column(Text, nullable=True)

    extracted_data: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    computed_totals: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    field_evidence: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    validation_errors: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    overall_confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)

    is_duplicate: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    duplicate_of_document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("documents.id", ondelete="SET NULL"),
        nullable=True,
    )

    approval_request_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("approval_requests.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    reviewed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="SET NULL"),
        nullable=True,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DocumentPage(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Per-page text, OCR blocks, and image preprocessing diagnostics."""

    __tablename__ = "document_pages"

    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    extraction_method: Mapped[str] = mapped_column(String(32), nullable=False)
    ocr_confidence: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    raw_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    ocr_blocks: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    image_quality: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
