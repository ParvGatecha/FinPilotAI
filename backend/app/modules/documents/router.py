"""Document intelligence API endpoints for upload, preview, review, and approval."""

import re
import uuid

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile, status
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.security import Permission, TenantContext, require_permission
from app.modules.documents import service
from app.modules.documents.engine.llm_provider import LLMExtractor
from app.modules.documents.engine.ocr_engine import OCREngine, get_default_ocr_engine
from app.modules.documents.models import DocumentRecord
from app.modules.documents.schemas import (
    DocumentApprovalRequest,
    DocumentCorrectionRequest,
    DocumentDeleteResponse,
    DocumentResponse,
)

router = APIRouter(prefix="/documents", tags=["documents"])


def get_ocr_engine() -> OCREngine:
    return get_default_ocr_engine()


def get_llm_extractor() -> LLMExtractor | None:
    return None


@router.get("/status")
def get_module_status() -> dict[str, str]:
    return {
        "module": "documents",
        "status": "active",
        "description": (
            "Document intelligence pipeline (PyMuPDF, OpenCV, PaddleOCR, LLM, validation)."
        ),
    }


@router.post("/upload", response_model=DocumentResponse, status_code=status.HTTP_201_CREATED)
async def upload_and_process_document(
    file: UploadFile = File(...),
    company_id: uuid.UUID | None = Form(default=None),
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_CREATE)),
    db: Session = Depends(get_db),
    ocr_engine: OCREngine = Depends(get_ocr_engine),
    llm_extractor: LLMExtractor | None = Depends(get_llm_extractor),
    settings: Settings = Depends(get_settings),
) -> DocumentRecord:
    file_bytes = await file.read()
    return service.ingest_and_process_document(
        db,
        ctx=ctx,
        filename=file.filename or "document.pdf",
        content_type=file.content_type or "application/octet-stream",
        file_bytes=file_bytes,
        company_id=company_id,
        ocr_engine=ocr_engine,
        llm_extractor=llm_extractor,
        settings=settings,
    )


@router.get("", response_model=list[DocumentResponse])
def list_documents(
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> list[DocumentRecord]:
    return service.list_documents(db, ctx=ctx)


@router.get("/{document_id}", response_model=DocumentResponse)
def get_document(
    document_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> DocumentRecord:
    return service.get_document_for_org(
        db, organization_id=ctx.organization_id, document_id=document_id
    )


@router.get("/{document_id}/file")
def preview_document_file(
    document_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Response:
    record = service.get_document_for_org(
        db, organization_id=ctx.organization_id, document_id=document_id
    )
    content = service.read_document_bytes(settings=settings, storage_path=record.storage_path)
    safe_cd_name = re.sub(r'["\r\n\\/;]+', "_", record.filename)
    return Response(
        content=content,
        media_type=record.content_type,
        headers={"Content-Disposition": f'inline; filename="{safe_cd_name}"'},
    )


@router.patch("/{document_id}/review", response_model=DocumentResponse)
def review_and_correct_document(
    document_id: uuid.UUID,
    payload: DocumentCorrectionRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> DocumentRecord:
    return service.apply_human_review_corrections(
        db, ctx=ctx, document_id=document_id, payload=payload
    )


@router.post("/{document_id}/approval", response_model=DocumentResponse)
def approve_or_reject_document(
    document_id: uuid.UUID,
    payload: DocumentApprovalRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_APPROVE)),
    db: Session = Depends(get_db),
) -> DocumentRecord:
    return service.decide_document_approval(db, ctx=ctx, document_id=document_id, payload=payload)


@router.delete("/{document_id}", response_model=DocumentDeleteResponse)
def delete_document(
    document_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> DocumentDeleteResponse:
    return service.delete_document(db, ctx=ctx, document_id=document_id, settings=settings)
