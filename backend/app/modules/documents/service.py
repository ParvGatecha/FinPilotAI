"""End-to-end document intelligence pipeline, storage, review, and approval service."""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError, ConflictError, ForbiddenError, NotFoundError
from app.core.security import TenantContext
from app.core.storage import get_storage_client
from app.modules.approvals.models import ApprovalRequest, ApprovalStatus
from app.modules.audit.service import record_audit_log
from app.modules.documents.engine.extractor import run_extraction
from app.modules.documents.engine.image_preprocessor import preprocess_image_for_ocr
from app.modules.documents.engine.llm_provider import HTTPLLMExtractor, LLMExtractor
from app.modules.documents.engine.ocr_engine import OCREngine, get_default_ocr_engine
from app.modules.documents.engine.pdf_processor import extract_pdf_pages
from app.modules.documents.engine.validator import (
    GSTIN_REGEX,
    compute_overall_confidence,
    validate_business_rules,
)
from app.modules.documents.models import (
    DocumentPage,
    DocumentPipelineStage,
    DocumentRecord,
    DocumentStatus,
)
from app.modules.documents.schemas import (
    DocumentApprovalRequest,
    DocumentCorrectionRequest,
    DocumentDeleteResponse,
    ExtractedDocumentData,
    FieldEvidence,
)
from app.modules.integrations.models import TallyMasterRecord
from app.modules.organizations.models import Company
from app.modules.organizations.service import verify_company_in_org

ALLOWED_CONTENT_TYPES = frozenset(
    {
        "application/pdf",
        "image/png",
        "image/jpeg",
        "image/jpg",
        "image/webp",
        "image/tiff",
    }
)
MAX_FILE_SIZE_BYTES = 20 * 1024 * 1024  # 20 MB


def _sanitize_filename(filename: str) -> str:
    leaf = filename.replace("\\", "/").split("/")[-1]
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", leaf).strip("._")
    return cleaned or "document.bin"


def _save_document_bytes(
    *,
    settings: Settings,
    organization_id: uuid.UUID,
    document_id: uuid.UUID,
    filename: str,
    content_type: str = "application/octet-stream",
    file_bytes: bytes,
) -> str:
    safe_name = _sanitize_filename(filename)
    object_path = f"{organization_id}/{document_id}_{safe_name}"
    storage = get_storage_client(settings)
    return storage.put_bytes(
        object_path=object_path,
        content=file_bytes,
        content_type=content_type,
    )


def read_document_bytes(*, settings: Settings, storage_path: str) -> bytes:
    storage = get_storage_client(settings)
    return storage.get_bytes(object_path=storage_path)


def resolve_tenant_own_gstins(
    db: Session,
    *,
    organization_id: uuid.UUID,
    company_id: uuid.UUID | None = None,
) -> list[str]:
    """Collect normalized 15-character own GSTINs from active companies and synced Tally company."""
    candidates: list[str] = []
    company_rows = db.scalars(
        select(Company)
        .where(Company.organization_id == organization_id, Company.is_active.is_(True))
        .order_by(Company.is_default.desc(), Company.created_at.asc())
    ).all()
    if company_id is not None:
        company_rows = sorted(company_rows, key=lambda c: c.id != company_id)
    for comp in company_rows:
        if comp.tax_id:
            candidates.append(comp.tax_id)

    tally_companies = db.scalars(
        select(TallyMasterRecord).where(
            TallyMasterRecord.organization_id == organization_id,
            TallyMasterRecord.master_type == "company",
        )
    ).all()
    for tc in tally_companies:
        if tc.gstin:
            candidates.append(tc.gstin)

    own_gstins: list[str] = []
    seen: set[str] = set()
    for raw in candidates:
        cleaned = raw.strip().upper()
        if GSTIN_REGEX.match(cleaned) and cleaned not in seen:
            seen.add(cleaned)
            own_gstins.append(cleaned)
    return own_gstins


def _resolve_llm_extractor(
    settings: Settings, override: LLMExtractor | None
) -> LLMExtractor | None:
    if override is not None:
        return override
    if settings.llm_provider == "deterministic":
        return None
    return HTTPLLMExtractor(settings=settings)


def ingest_and_process_document(
    db: Session,
    *,
    ctx: TenantContext,
    filename: str,
    content_type: str,
    file_bytes: bytes,
    company_id: uuid.UUID | None = None,
    ocr_engine: OCREngine | None = None,
    llm_extractor: LLMExtractor | None = None,
    settings: Settings | None = None,
) -> DocumentRecord:
    """Execute the complete document intelligence pipeline from upload to review-ready state."""
    cfg = settings or get_settings()

    # Stage 1 & 2: Upload & File Validation
    if not file_bytes:
        raise AppError("Uploaded file is empty.", code="EMPTY_FILE", status_code=400)
    if len(file_bytes) > MAX_FILE_SIZE_BYTES:
        raise AppError("File exceeds 20 MB limit.", code="FILE_TOO_LARGE", status_code=413)

    validated_company_id = verify_company_in_org(
        db, organization_id=ctx.organization_id, company_id=company_id
    )

    clean_filename = _sanitize_filename(filename)
    lower_name = clean_filename.lower()
    is_pdf = content_type == "application/pdf" or lower_name.endswith(".pdf")
    if content_type not in ALLOWED_CONTENT_TYPES and not (
        lower_name.endswith((".pdf", ".png", ".jpg", ".jpeg", ".webp", ".tiff"))
    ):
        raise AppError(
            message=f"Unsupported document file type: {content_type}",
            code="UNSUPPORTED_FILE_TYPE",
            status_code=400,
        )

    # Pre-validate document bytes before persisting files to storage
    if is_pdf:
        pdf_pages = extract_pdf_pages(file_bytes)
    else:
        pre_image = preprocess_image_for_ocr(file_bytes)

    doc_id = uuid.uuid4()
    file_sha256 = hashlib.sha256(file_bytes).hexdigest()
    storage_path = _save_document_bytes(
        settings=cfg,
        organization_id=ctx.organization_id,
        document_id=doc_id,
        filename=clean_filename,
        content_type="application/pdf" if is_pdf else content_type,
        file_bytes=file_bytes,
    )

    record = DocumentRecord(
        id=doc_id,
        organization_id=ctx.organization_id,
        company_id=validated_company_id,
        uploaded_by_user_id=ctx.user_id,
        filename=clean_filename,
        content_type="application/pdf" if is_pdf else content_type,
        file_size_bytes=len(file_bytes),
        file_sha256=file_sha256,
        storage_path=storage_path,
        pipeline_stage=DocumentPipelineStage.PDF_IMAGE_PROCESSING,
        status=DocumentStatus.PROCESSING,
    )
    db.add(record)
    db.flush()

    # Stage 3 & 4: PDF/Image Processing + OCR fallback
    active_ocr = ocr_engine or get_default_ocr_engine()
    page_texts: list[str] = []
    all_blocks: list[dict[str, Any]] = []
    llm_page_images: list[bytes] = []
    ocr_used = False
    ocr_confidences: list[float] = []
    quality_scores: list[float] = []

    if is_pdf:
        record.page_count = len(pdf_pages)
        for p in pdf_pages:
            if p.needs_ocr and p.rendered_png is not None:
                ocr_used = True
                record.pipeline_stage = DocumentPipelineStage.OCR
                pre = preprocess_image_for_ocr(p.rendered_png)
                if len(llm_page_images) < 3:
                    llm_page_images.append(pre.png_bytes)
                quality_scores.append(pre.quality_score)
                ocr_res = active_ocr.extract_text(pre.png_bytes, page_number=p.page_number)
                ocr_confidences.append(ocr_res.mean_confidence)
                page_texts.append(ocr_res.full_text)
                blk_dicts: list[dict[str, Any]] = [
                    {
                        "page": b.page,
                        "text": b.text,
                        "bbox": b.bbox,
                        "confidence": b.confidence,
                    }
                    for b in ocr_res.blocks
                ]
                all_blocks.extend(blk_dicts)
                db.add(
                    DocumentPage(
                        organization_id=ctx.organization_id,
                        document_id=record.id,
                        page_number=p.page_number,
                        extraction_method="ocr",
                        ocr_confidence=ocr_res.mean_confidence,
                        raw_text=ocr_res.full_text,
                        ocr_blocks=blk_dicts,
                        image_quality={
                            "quality_score": pre.quality_score,
                            "blur_score": pre.blur_score,
                            "deskew_angle": pre.deskew_angle,
                            "is_low_quality": pre.is_low_quality,
                        },
                    )
                )
            else:
                page_texts.append(p.native_text)
                blk_dicts = [
                    {"page": p.page_number, "text": b["text"], "bbox": b["bbox"]} for b in p.blocks
                ]
                all_blocks.extend(blk_dicts)
                db.add(
                    DocumentPage(
                        organization_id=ctx.organization_id,
                        document_id=record.id,
                        page_number=p.page_number,
                        extraction_method="pymupdf_text",
                        ocr_confidence=1.0,
                        raw_text=p.native_text,
                        ocr_blocks=blk_dicts,
                    )
                )
    else:
        record.page_count = 1
        ocr_used = True
        record.pipeline_stage = DocumentPipelineStage.OCR
        pre = pre_image
        llm_page_images.append(pre.png_bytes)
        quality_scores.append(pre.quality_score)
        ocr_res = active_ocr.extract_text(pre.png_bytes, page_number=1)
        ocr_confidences.append(ocr_res.mean_confidence)
        page_texts.append(ocr_res.full_text)
        blk_dicts = [
            {"page": b.page, "text": b.text, "bbox": b.bbox, "confidence": b.confidence}
            for b in ocr_res.blocks
        ]
        all_blocks.extend(blk_dicts)
        db.add(
            DocumentPage(
                organization_id=ctx.organization_id,
                document_id=record.id,
                page_number=1,
                extraction_method="ocr",
                ocr_confidence=ocr_res.mean_confidence,
                raw_text=ocr_res.full_text,
                ocr_blocks=blk_dicts,
                image_quality={
                    "quality_score": pre.quality_score,
                    "blur_score": pre.blur_score,
                    "deskew_angle": pre.deskew_angle,
                    "is_low_quality": pre.is_low_quality,
                },
            )
        )

    full_text = "\n\n".join(page_texts).strip()
    mean_ocr_conf = (
        round(sum(ocr_confidences) / len(ocr_confidences), 3) if ocr_confidences else 1.0
    )
    mean_quality = round(sum(quality_scores) / len(quality_scores), 3) if quality_scores else None

    record.ocr_used = ocr_used
    record.image_quality_score = mean_quality
    record.extracted_text = full_text

    # Stage 5, 6, 7: Classification, Structured Extraction & Schema Validation
    record.pipeline_stage = DocumentPipelineStage.EXTRACTION
    active_llm = _resolve_llm_extractor(cfg, llm_extractor)
    own_gstins = resolve_tenant_own_gstins(
        db, organization_id=ctx.organization_id, company_id=validated_company_id
    )
    doc_type, class_conf, extracted_data, field_evidence = run_extraction(
        text=full_text,
        filename=record.filename,
        page_blocks=all_blocks,
        source_label="ocr" if ocr_used else "pdf_text",
        ocr_confidence=mean_ocr_conf,
        llm_extractor=active_llm,
        page_images=llm_page_images or None,
        own_gstins=own_gstins or None,
    )
    record.document_type = doc_type
    record.classification_confidence = class_conf
    record.extracted_data = extracted_data.model_dump(mode="json")
    record.field_evidence = {k: v.model_dump(mode="json") for k, v in field_evidence.items()}

    # Stage 8: Business Rule Validation & Deterministic Arithmetic
    record.pipeline_stage = DocumentPipelineStage.BUSINESS_RULE_VALIDATION
    totals, issues, duplicate_of = validate_business_rules(
        db,
        organization_id=ctx.organization_id,
        document_id=record.id,
        document_type=doc_type,
        file_sha256=file_sha256,
        data=extracted_data,
        image_quality_score=mean_quality,
    )
    record.computed_totals = totals.model_dump(mode="json")
    record.validation_errors = [item.model_dump(mode="json") for item in issues]
    record.is_duplicate = duplicate_of is not None
    record.duplicate_of_document_id = duplicate_of
    record.overall_confidence = compute_overall_confidence(
        classification_confidence=class_conf,
        evidence=field_evidence,
        issues=issues,
        image_quality_score=mean_quality,
    )

    has_errors = any(item.severity == "error" for item in issues)
    record.pipeline_stage = DocumentPipelineStage.HUMAN_REVIEW
    record.status = (
        DocumentStatus.NEEDS_REVIEW
        if (has_errors or record.overall_confidence < 0.85)
        else DocumentStatus.VALIDATED
    )

    # Create pending approval request for human sign-off
    approval_amount = (
        totals.computed_total if totals.computed_total > Decimal("0") else Decimal("0.00")
    )
    approval = ApprovalRequest(
        organization_id=ctx.organization_id,
        resource_type="document",
        resource_id=record.id,
        status=ApprovalStatus.PENDING,
        requested_by_user_id=ctx.user_id,
        amount=approval_amount,
        currency="INR",
        notes=f"Document intelligence review for {record.filename} ({doc_type.value})",
    )
    db.add(approval)
    db.flush()
    record.approval_request_id = approval.id

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="document.ingested",
        resource_type="document",
        resource_id=record.id,
        after_state={
            "filename": record.filename,
            "document_type": doc_type.value,
            "status": record.status.value,
            "is_duplicate": record.is_duplicate,
        },
    )
    db.commit()
    db.refresh(record)
    return record


def get_document_for_org(
    db: Session, *, organization_id: uuid.UUID, document_id: uuid.UUID
) -> DocumentRecord:
    doc = db.scalar(
        select(DocumentRecord).where(
            DocumentRecord.id == document_id,
            DocumentRecord.organization_id == organization_id,
        )
    )
    if doc is None:
        raise NotFoundError("Document not found in this organization.")
    return doc


def list_documents(db: Session, *, ctx: TenantContext) -> list[DocumentRecord]:
    return list(
        db.scalars(
            select(DocumentRecord)
            .where(DocumentRecord.organization_id == ctx.organization_id)
            .order_by(DocumentRecord.created_at.desc())
        ).all()
    )


def apply_human_review_corrections(
    db: Session,
    *,
    ctx: TenantContext,
    document_id: uuid.UUID,
    payload: DocumentCorrectionRequest,
) -> DocumentRecord:
    """Persist human corrections, recompute deterministic totals, and re-run business rules."""
    record = get_document_for_org(db, organization_id=ctx.organization_id, document_id=document_id)
    if record.status == DocumentStatus.APPROVED:
        raise ConflictError("Approved documents cannot be modified.")

    before_data = record.extracted_data
    new_type = payload.document_type or record.document_type
    data = ExtractedDocumentData.model_validate(payload.extracted_data)

    existing_evidence = dict(record.field_evidence or {})
    for field_name in (
        "document_number",
        "document_date",
        "gstin",
        "pan",
        "billing_address",
        "shipping_address",
        "taxable_amount",
        "cgst_amount",
        "sgst_amount",
        "igst_amount",
        "total_amount",
        "payment_terms",
        "due_date",
    ):
        val = getattr(data, field_name)
        existing_evidence[field_name] = FieldEvidence(
            value=str(val) if val is not None else None,
            confidence=1.0 if val is not None else 0.0,
            source="human" if val is not None else "missing",
            needs_review=val is None,
        ).model_dump(mode="json")

    existing_evidence["supplier.name"] = FieldEvidence(
        value=data.supplier.name,
        confidence=1.0 if data.supplier.name else 0.0,
        source="human" if data.supplier.name else "missing",
        needs_review=not bool(data.supplier.name),
    ).model_dump(mode="json")
    existing_evidence["customer.name"] = FieldEvidence(
        value=data.customer.name,
        confidence=1.0 if data.customer.name else 0.0,
        source="human" if data.customer.name else "missing",
        needs_review=not bool(data.customer.name),
    ).model_dump(mode="json")

    totals, issues, duplicate_of = validate_business_rules(
        db,
        organization_id=ctx.organization_id,
        document_id=record.id,
        document_type=new_type,
        file_sha256=record.file_sha256,
        data=data,
        image_quality_score=record.image_quality_score,
    )

    record.document_type = new_type
    record.extracted_data = data.model_dump(mode="json")
    record.computed_totals = totals.model_dump(mode="json")
    record.field_evidence = existing_evidence
    record.validation_errors = [item.model_dump(mode="json") for item in issues]
    record.is_duplicate = duplicate_of is not None
    record.duplicate_of_document_id = duplicate_of
    record.overall_confidence = 1.0 if not any(i.severity == "error" for i in issues) else 0.7
    record.reviewed_by_user_id = ctx.user_id
    record.reviewed_at = datetime.now(UTC)
    record.pipeline_stage = DocumentPipelineStage.HUMAN_REVIEW
    record.status = (
        DocumentStatus.NEEDS_REVIEW
        if any(i.severity == "error" for i in issues)
        else DocumentStatus.VALIDATED
    )

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="document.reviewed_corrected",
        resource_type="document",
        resource_id=record.id,
        before_state={"extracted_data": before_data},
        after_state={"extracted_data": record.extracted_data, "status": record.status.value},
    )
    db.commit()
    db.refresh(record)
    return record


def decide_document_approval(
    db: Session,
    *,
    ctx: TenantContext,
    document_id: uuid.UUID,
    payload: DocumentApprovalRequest,
) -> DocumentRecord:
    """Approve or reject a validated document, enforcing blocking validation checks."""
    record = get_document_for_org(db, organization_id=ctx.organization_id, document_id=document_id)
    if payload.approve:
        blocking = [
            err
            for err in record.validation_errors
            if err.get("severity") == "error"
            and not (payload.allow_duplicate_override and err.get("code") == "DUPLICATE_DOCUMENT")
        ]
        if blocking:
            raise ForbiddenError(
                "Document has unresolved validation errors and cannot be approved until corrected."
            )

    approval = (
        db.scalar(
            select(ApprovalRequest).where(
                ApprovalRequest.id == record.approval_request_id,
                ApprovalRequest.organization_id == ctx.organization_id,
            )
        )
        if record.approval_request_id
        else None
    )
    if approval is not None:
        approval.status = ApprovalStatus.APPROVED if payload.approve else ApprovalStatus.REJECTED
        approval.reviewed_by_user_id = ctx.user_id
        approval.reviewed_at = datetime.now(UTC)
        if payload.notes:
            approval.notes = payload.notes

    record.pipeline_stage = DocumentPipelineStage.APPROVAL
    record.status = DocumentStatus.APPROVED if payload.approve else DocumentStatus.REJECTED
    record.reviewed_by_user_id = ctx.user_id
    record.reviewed_at = datetime.now(UTC)

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="document.approved" if payload.approve else "document.rejected",
        resource_type="document",
        resource_id=record.id,
        after_state={"status": record.status.value, "notes": payload.notes},
    )
    db.commit()
    db.refresh(record)
    return record


def delete_document(
    db: Session,
    *,
    ctx: TenantContext,
    document_id: uuid.UUID,
    settings: Settings | None = None,
) -> DocumentDeleteResponse:
    """Delete an unapproved/unposted document, draft trade links, DB pages, and stored file."""
    from app.modules.accounting.models import (
        EWayBillRecord,
        TradeOrderRecord,
        TradeTransaction,
        TradeTransactionStatus,
    )
    from app.modules.gst.models import GstNoticeRecord
    from app.modules.work_orders.models import WorkOrderProject

    cfg = settings or get_settings()
    record = get_document_for_org(db, organization_id=ctx.organization_id, document_id=document_id)

    if record.status == DocumentStatus.APPROVED:
        raise ConflictError("Approved documents cannot be deleted.")

    work_order = db.scalar(
        select(WorkOrderProject).where(
            WorkOrderProject.organization_id == ctx.organization_id,
            WorkOrderProject.source_document_id == record.id,
        )
    )
    if work_order is not None:
        raise ConflictError("Document is linked to a work order and cannot be deleted.")

    trade_txs = list(
        db.scalars(
            select(TradeTransaction).where(
                TradeTransaction.organization_id == ctx.organization_id,
                TradeTransaction.source_document_id == record.id,
            )
        ).all()
    )
    locked_statuses = {
        TradeTransactionStatus.PENDING_CHECKER,
        TradeTransactionStatus.APPROVED,
        TradeTransactionStatus.POSTED,
    }
    if any(tx.status in locked_statuses for tx in trade_txs):
        raise ConflictError(
            "Document is linked to an approved or posted accounting transaction and cannot be "
            "deleted."
        )

    storage_path = record.storage_path
    filename = record.filename
    approval_id = record.approval_request_id
    before_state = {
        "filename": filename,
        "document_type": record.document_type.value,
        "status": record.status.value,
        "removed_draft_transactions": [str(tx.id) for tx in trade_txs],
    }

    # Clear soft references before deleting document & unposted automation drafts
    db.execute(
        update(DocumentRecord)
        .where(
            DocumentRecord.organization_id == ctx.organization_id,
            DocumentRecord.duplicate_of_document_id == record.id,
        )
        .values(duplicate_of_document_id=None)
    )
    db.execute(
        update(GstNoticeRecord)
        .where(
            GstNoticeRecord.organization_id == ctx.organization_id,
            GstNoticeRecord.source_document_id == record.id,
        )
        .values(source_document_id=None)
    )

    tx_ids = [tx.id for tx in trade_txs]
    if tx_ids:
        db.execute(
            update(EWayBillRecord)
            .where(
                EWayBillRecord.organization_id == ctx.organization_id,
                EWayBillRecord.linked_trade_transaction_id.in_(tx_ids),
            )
            .values(linked_trade_transaction_id=None, link_status="unlinked")
        )
        db.execute(
            delete(EWayBillRecord).where(
                EWayBillRecord.organization_id == ctx.organization_id,
                EWayBillRecord.trade_transaction_id.in_(tx_ids),
            )
        )
    db.execute(
        delete(EWayBillRecord).where(
            EWayBillRecord.organization_id == ctx.organization_id,
            EWayBillRecord.source_document_id == record.id,
        )
    )
    for tx in trade_txs:
        tx.linked_order_id = None
        tx.workflow_instance_id = None
    db.flush()
    for tx in trade_txs:
        db.delete(tx)
    db.flush()

    trade_orders = list(
        db.scalars(
            select(TradeOrderRecord).where(
                TradeOrderRecord.organization_id == ctx.organization_id,
                TradeOrderRecord.source_document_id == record.id,
            )
        ).all()
    )
    for order in trade_orders:
        linked_wo = db.scalar(
            select(WorkOrderProject).where(
                WorkOrderProject.organization_id == ctx.organization_id,
                WorkOrderProject.draft_sales_order_id == order.id,
            )
        )
        if linked_wo is not None:
            raise ConflictError("Document trade order is linked to a work order and cannot delete.")
        db.execute(
            update(TradeTransaction)
            .where(
                TradeTransaction.organization_id == ctx.organization_id,
                TradeTransaction.linked_order_id == order.id,
            )
            .values(linked_order_id=None)
        )
        db.delete(order)

    db.execute(
        delete(DocumentPage).where(
            DocumentPage.organization_id == ctx.organization_id,
            DocumentPage.document_id == record.id,
        )
    )
    db.delete(record)
    db.flush()

    if approval_id is not None:
        other_doc = db.scalar(
            select(DocumentRecord.id).where(DocumentRecord.approval_request_id == approval_id)
        )
        if other_doc is None:
            db.execute(
                delete(ApprovalRequest).where(
                    ApprovalRequest.id == approval_id,
                    ApprovalRequest.organization_id == ctx.organization_id,
                )
            )

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="document.deleted",
        resource_type="document",
        resource_id=document_id,
        before_state=before_state,
    )
    db.commit()

    get_storage_client(cfg).delete_object(object_path=storage_path)
    return DocumentDeleteResponse(deleted=True, document_id=document_id, filename=filename)
