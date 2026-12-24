"""Accounting module router with Sales & Purchase Automation endpoints."""

import uuid
from datetime import date as dt_date
from decimal import Decimal

from fastapi import APIRouter, Depends, File, Form, Header, Query, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.exceptions import NotFoundError
from app.core.security import (
    Permission,
    TenantContext,
    get_current_tenant_context,
    require_permission,
)
from app.modules.accounting import automation_service, email_ingestion_service, journal_service
from app.modules.accounting.email_ingestion_service import IMAPFactory
from app.modules.accounting.journal_service import HTTPJournalLLMSuggester, JournalLLMSuggester
from app.modules.accounting.models import (
    EWayBillRecord,
    IngestionChannelConfig,
    JournalImportBatch,
    JournalMappingRule,
    TradeFlowSide,
    TradeOrderRecord,
    TradeTransaction,
)
from app.modules.accounting.schemas import (
    CreateMissingLedgersRequest,
    EmailIngestionPayload,
    EmailMailboxConfigResponse,
    EmailMailboxConfigUpsert,
    EmailMailboxSyncResult,
    EWayBillResponse,
    IngestionChannelConfigResponse,
    IngestionChannelConfigUpsert,
    JournalBatchConfigureRequest,
    JournalGenerateDraftsRequest,
    JournalImportBatchResponse,
    JournalMappingRuleCreate,
    JournalMappingRuleResponse,
    JournalRowMappingsUpdateRequest,
    RetryTallyPostRequest,
    TallyChartOfAccountsResponse,
    TradeApprovalActionRequest,
    TradeMappingUpdateRequest,
    TradeOrderResponse,
    TradeTransactionResponse,
    WhatsAppIngestionPayload,
)
from app.modules.documents.engine.llm_provider import LLMExtractor
from app.modules.documents.engine.ocr_engine import OCREngine
from app.modules.documents.router import get_llm_extractor, get_ocr_engine

router = APIRouter(prefix="/accounting", tags=["accounting"])


def get_imap_factory() -> IMAPFactory | None:
    """Dependency hook allowing tests to inject an in-memory IMAP transport."""
    return None


@router.get("/status")
def get_module_status() -> dict[str, str]:
    return {
        "module": "accounting",
        "status": "active",
        "description": (
            "Sales & Purchase automation, ledger matching, approvals, "
            "and Tally voucher orchestration."
        ),
    }


@router.get("/invoices")
def list_invoices_guard(
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
) -> dict[str, object]:
    return {"organization_id": str(ctx.organization_id), "items": []}


@router.post("/invoices")
def create_invoice_guard(
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_CREATE)),
) -> dict[str, str]:
    return {
        "organization_id": str(ctx.organization_id),
        "permission": Permission.INVOICES_CREATE.value,
    }


@router.patch("/invoices/{invoice_id}")
def edit_invoice_guard(
    invoice_id: str,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
) -> dict[str, str]:
    return {
        "organization_id": str(ctx.organization_id),
        "invoice_id": invoice_id,
        "permission": Permission.INVOICES_EDIT.value,
    }


@router.post("/invoices/{invoice_id}/approve")
def approve_invoice_guard(
    invoice_id: str,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_APPROVE)),
) -> dict[str, str]:
    return {
        "organization_id": str(ctx.organization_id),
        "invoice_id": invoice_id,
        "permission": Permission.INVOICES_APPROVE.value,
    }


@router.post("/vouchers/post")
def post_voucher_guard(
    ctx: TenantContext = Depends(require_permission(Permission.VOUCHERS_POST)),
) -> dict[str, str]:
    return {
        "organization_id": str(ctx.organization_id),
        "permission": Permission.VOUCHERS_POST.value,
    }


# --- Sales & Purchase Automation Endpoints ---


@router.get(
    "/automation/channels",
    response_model=list[IngestionChannelConfigResponse],
)
def list_ingestion_channels(
    ctx: TenantContext = Depends(require_permission(Permission.INTEGRATIONS_MANAGE)),
    db: Session = Depends(get_db),
) -> list[IngestionChannelConfig]:
    return list(
        db.scalars(
            select(IngestionChannelConfig).where(
                IngestionChannelConfig.organization_id == ctx.organization_id
            )
        ).all()
    )


@router.put(
    "/automation/channels",
    response_model=IngestionChannelConfigResponse,
)
def upsert_ingestion_channel(
    payload: IngestionChannelConfigUpsert,
    ctx: TenantContext = Depends(require_permission(Permission.INTEGRATIONS_MANAGE)),
    db: Session = Depends(get_db),
) -> IngestionChannelConfig:
    return automation_service.configure_ingestion_channel(db, ctx=ctx, payload=payload)


@router.get(
    "/automation/email-mailbox",
    response_model=EmailMailboxConfigResponse | None,
)
def get_email_mailbox_config(
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> EmailMailboxConfigResponse | None:
    return email_ingestion_service.get_mailbox_config(db, ctx=ctx)


@router.put(
    "/automation/email-mailbox",
    response_model=EmailMailboxConfigResponse,
)
def upsert_email_mailbox_config(
    payload: EmailMailboxConfigUpsert,
    ctx: TenantContext = Depends(require_permission(Permission.INTEGRATIONS_MANAGE)),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> EmailMailboxConfigResponse:
    return email_ingestion_service.upsert_mailbox_config(
        db, ctx=ctx, payload=payload, settings=settings
    )


@router.post(
    "/automation/email-mailbox/sync",
    response_model=EmailMailboxSyncResult,
)
def sync_email_mailbox_now(
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_CREATE)),
    db: Session = Depends(get_db),
    imap_factory: IMAPFactory | None = Depends(get_imap_factory),
    ocr_engine: OCREngine = Depends(get_ocr_engine),
    llm_extractor: LLMExtractor | None = Depends(get_llm_extractor),
    settings: Settings = Depends(get_settings),
) -> EmailMailboxSyncResult:
    return email_ingestion_service.sync_mailbox_for_org(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        settings=settings,
        imap_factory=imap_factory,
        ocr_engine=ocr_engine,
        llm_extractor=llm_extractor,
    )


@router.post(
    "/automation/upload",
    response_model=TradeTransactionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_trade_document(
    file: UploadFile = File(...),
    tally_connection_id: uuid.UUID | None = Form(default=None),
    company_id: uuid.UUID | None = Form(default=None),
    assigned_reviewer_id: uuid.UUID | None = Form(default=None),
    assigned_checker_id: uuid.UUID | None = Form(default=None),
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_CREATE)),
    db: Session = Depends(get_db),
    ocr_engine: OCREngine = Depends(get_ocr_engine),
    llm_extractor: LLMExtractor | None = Depends(get_llm_extractor),
    settings: Settings = Depends(get_settings),
) -> TradeTransactionResponse:
    file_bytes = await file.read()
    tx = automation_service.process_trade_document(
        db,
        ctx=ctx,
        filename=file.filename or "document.pdf",
        content_type=file.content_type or "application/octet-stream",
        file_bytes=file_bytes,
        tally_connection_id=tally_connection_id,
        company_id=company_id,
        assigned_reviewer_id=assigned_reviewer_id,
        assigned_checker_id=assigned_checker_id,
        ocr_engine=ocr_engine,
        llm_extractor=llm_extractor,
        settings=settings,
    )
    return automation_service.serialize_trade_transaction(db, tx=tx)


@router.post(
    "/automation/from-document/{document_id}",
    response_model=TradeTransactionResponse,
    status_code=status.HTTP_201_CREATED,
)
def route_existing_document(
    document_id: uuid.UUID,
    tally_connection_id: uuid.UUID | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_CREATE)),
    db: Session = Depends(get_db),
) -> TradeTransactionResponse:
    tx = automation_service.route_existing_document_to_trade_automation(
        db,
        ctx=ctx,
        document_id=document_id,
        tally_connection_id=tally_connection_id,
    )
    return automation_service.serialize_trade_transaction(db, tx=tx)


@router.post(
    "/automation/ingest/email",
    response_model=TradeTransactionResponse,
    status_code=status.HTTP_201_CREATED,
)
def ingest_email_document(
    payload: EmailIngestionPayload,
    x_ingestion_secret: str | None = Header(default=None),
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_CREATE)),
    db: Session = Depends(get_db),
    ocr_engine: OCREngine = Depends(get_ocr_engine),
    llm_extractor: LLMExtractor | None = Depends(get_llm_extractor),
    settings: Settings = Depends(get_settings),
) -> TradeTransactionResponse:
    tx = automation_service.ingest_from_email(
        db,
        ctx=ctx,
        payload=payload,
        provided_secret=x_ingestion_secret,
        ocr_engine=ocr_engine,
        llm_extractor=llm_extractor,
        settings=settings,
    )
    return automation_service.serialize_trade_transaction(db, tx=tx)


@router.post(
    "/automation/ingest/whatsapp",
    response_model=TradeTransactionResponse,
    status_code=status.HTTP_201_CREATED,
)
def ingest_whatsapp_document(
    payload: WhatsAppIngestionPayload,
    x_ingestion_secret: str | None = Header(default=None),
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_CREATE)),
    db: Session = Depends(get_db),
    ocr_engine: OCREngine = Depends(get_ocr_engine),
    llm_extractor: LLMExtractor | None = Depends(get_llm_extractor),
    settings: Settings = Depends(get_settings),
) -> TradeTransactionResponse:
    tx = automation_service.ingest_from_whatsapp(
        db,
        ctx=ctx,
        payload=payload,
        provided_secret=x_ingestion_secret,
        ocr_engine=ocr_engine,
        llm_extractor=llm_extractor,
        settings=settings,
    )
    return automation_service.serialize_trade_transaction(db, tx=tx)


@router.get("/automation/transactions", response_model=list[TradeTransactionResponse])
def list_trade_transactions(
    flow_side: TradeFlowSide | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> list[TradeTransactionResponse]:
    stmt = select(TradeTransaction).where(TradeTransaction.organization_id == ctx.organization_id)
    if flow_side is not None:
        stmt = stmt.where(TradeTransaction.flow_side == flow_side)
    rows = db.scalars(stmt.order_by(TradeTransaction.created_at.desc())).all()
    return [automation_service.serialize_trade_transaction(db, tx=row) for row in rows]


@router.get(
    "/automation/transactions/{transaction_id}",
    response_model=TradeTransactionResponse,
)
def get_trade_transaction(
    transaction_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> TradeTransactionResponse:
    tx = db.scalar(
        select(TradeTransaction).where(
            TradeTransaction.id == transaction_id,
            TradeTransaction.organization_id == ctx.organization_id,
        )
    )
    if tx is None:
        raise NotFoundError("Trade transaction not found in this organization.")
    return automation_service.serialize_trade_transaction(db, tx=tx)


@router.get("/automation/orders", response_model=list[TradeOrderResponse])
def list_trade_orders(
    order_type: str | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> list[TradeOrderRecord]:
    stmt = select(TradeOrderRecord).where(TradeOrderRecord.organization_id == ctx.organization_id)
    if order_type:
        stmt = stmt.where(TradeOrderRecord.order_type == order_type)
    return list(db.scalars(stmt.order_by(TradeOrderRecord.created_at.desc())).all())


@router.get("/automation/eway-bills", response_model=list[EWayBillResponse])
def list_eway_bills(
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> list[EWayBillRecord]:
    return list(
        db.scalars(
            select(EWayBillRecord)
            .where(EWayBillRecord.organization_id == ctx.organization_id)
            .order_by(EWayBillRecord.created_at.desc())
        ).all()
    )


@router.patch(
    "/automation/transactions/{transaction_id}/mapping",
    response_model=TradeTransactionResponse,
)
def update_transaction_mapping(
    transaction_id: uuid.UUID,
    payload: TradeMappingUpdateRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> TradeTransactionResponse:
    tx = automation_service.update_mapping_and_route(
        db, ctx=ctx, transaction_id=transaction_id, payload=payload
    )
    return automation_service.serialize_trade_transaction(db, tx=tx)


@router.post(
    "/automation/transactions/{transaction_id}/create-missing-ledgers",
    response_model=TradeTransactionResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_missing_ledgers_in_tally(
    transaction_id: uuid.UUID,
    payload: CreateMissingLedgersRequest | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> TradeTransactionResponse:
    tx = automation_service.create_missing_ledgers_for_transaction(
        db,
        ctx=ctx,
        transaction_id=transaction_id,
        payload=payload or CreateMissingLedgersRequest(),
        idempotency_key=idempotency_key,
    )
    return automation_service.serialize_trade_transaction(db, tx=tx)


@router.post(
    "/automation/transactions/{transaction_id}/retry-post",
    response_model=TradeTransactionResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def retry_failed_tally_post(
    transaction_id: uuid.UUID,
    payload: RetryTallyPostRequest | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_APPROVE)),
    db: Session = Depends(get_db),
) -> TradeTransactionResponse:
    tx = automation_service.retry_failed_tally_post(
        db,
        ctx=ctx,
        transaction_id=transaction_id,
        payload=payload or RetryTallyPostRequest(),
    )
    return automation_service.serialize_trade_transaction(db, tx=tx)


@router.post(
    "/automation/transactions/{transaction_id}/reviewer-approve",
    response_model=TradeTransactionResponse,
)
def reviewer_approve_trade_transaction(
    transaction_id: uuid.UUID,
    payload: TradeApprovalActionRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> TradeTransactionResponse:
    tx = automation_service.reviewer_approve_transaction(
        db, ctx=ctx, transaction_id=transaction_id, payload=payload
    )
    return automation_service.serialize_trade_transaction(db, tx=tx)


@router.post(
    "/automation/transactions/{transaction_id}/checker-approve",
    response_model=TradeTransactionResponse,
)
def checker_approve_trade_transaction(
    transaction_id: uuid.UUID,
    payload: TradeApprovalActionRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_APPROVE)),
    db: Session = Depends(get_db),
) -> TradeTransactionResponse:
    effective_key = idempotency_key or f"chk-post-{transaction_id}"
    tx = automation_service.checker_approve_and_post_transaction(
        db,
        ctx=ctx,
        transaction_id=transaction_id,
        payload=payload,
        idempotency_key=effective_key,
    )
    return automation_service.serialize_trade_transaction(db, tx=tx)


@router.post(
    "/automation/transactions/{transaction_id}/reject",
    response_model=TradeTransactionResponse,
)
def reject_trade_transaction(
    transaction_id: uuid.UUID,
    payload: TradeApprovalActionRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> TradeTransactionResponse:
    tx = automation_service.reject_transaction(
        db, ctx=ctx, transaction_id=transaction_id, payload=payload
    )
    return automation_service.serialize_trade_transaction(db, tx=tx)


@router.post(
    "/automation/transactions/{transaction_id}/sync-posting-result",
    response_model=TradeTransactionResponse,
)
def sync_trade_posting_result(
    transaction_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> TradeTransactionResponse:
    tx = automation_service.sync_transaction_posting_result(
        db, ctx=ctx, transaction_id=transaction_id
    )
    return automation_service.serialize_trade_transaction(db, tx=tx)


# --- Automated Excel Journal Preparation Endpoints ---


def get_journal_llm_suggester(
    settings: Settings = Depends(get_settings),
) -> JournalLLMSuggester:
    return HTTPJournalLLMSuggester(settings=settings)


@router.get("/journals/chart-of-accounts", response_model=TallyChartOfAccountsResponse)
def get_tally_chart_of_accounts(
    tally_connection_id: uuid.UUID | None = None,
    refresh_from_tally: bool = False,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> TallyChartOfAccountsResponse:
    return journal_service.fetch_chart_of_accounts(
        db,
        ctx=ctx,
        connection_id=tally_connection_id,
        refresh_from_tally=refresh_from_tally,
    )


@router.get("/journals/rules", response_model=list[JournalMappingRuleResponse])
def list_journal_mapping_rules(
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> list[JournalMappingRule]:
    return journal_service.list_mapping_rules(db, ctx=ctx)


@router.post(
    "/journals/rules",
    response_model=JournalMappingRuleResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_journal_mapping_rule(
    payload: JournalMappingRuleCreate,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> JournalMappingRule:
    return journal_service.create_mapping_rule(db, ctx=ctx, payload=payload)


@router.post(
    "/journals/upload",
    response_model=JournalImportBatchResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_journal_excel(
    file: UploadFile = File(...),
    tally_connection_id: uuid.UUID | None = Form(default=None),
    company_id: uuid.UUID | None = Form(default=None),
    sheet_name: str | None = Form(default=None),
    header_row_index: int | None = Form(default=None),
    grouping_mode: str = Form(default="single_voucher"),
    default_offset_ledger: str | None = Form(default=None),
    use_llm_suggestions: bool = Form(default=False),
    column_mapping_json: str | None = Form(default=None),
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_CREATE)),
    db: Session = Depends(get_db),
    llm_suggester: JournalLLMSuggester = Depends(get_journal_llm_suggester),
) -> JournalImportBatchResponse:
    file_bytes = await file.read()
    batch = journal_service.upload_journal_spreadsheet(
        db,
        ctx=ctx,
        filename=file.filename or "journal.xlsx",
        content_type=file.content_type or "application/octet-stream",
        file_bytes=file_bytes,
        tally_connection_id=tally_connection_id,
        company_id=company_id,
        sheet_name=sheet_name,
        header_row_index=header_row_index,
        grouping_mode=grouping_mode,
        default_offset_ledger=default_offset_ledger,
        use_llm_suggestions=use_llm_suggestions,
        column_mapping_json=column_mapping_json,
        llm_suggester=llm_suggester,
    )
    return journal_service.serialize_journal_batch(db, batch=batch)


@router.get("/journals/batches", response_model=list[JournalImportBatchResponse])
def list_journal_batches(
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> list[JournalImportBatchResponse]:
    batches = list(
        db.scalars(
            select(JournalImportBatch)
            .where(JournalImportBatch.organization_id == ctx.organization_id)
            .order_by(JournalImportBatch.created_at.desc())
        ).all()
    )
    return [
        journal_service.serialize_journal_batch(
            db, batch=journal_service.sync_pending_ledger_job(db, batch=b)
        )
        for b in batches
    ]


@router.get("/journals/batches/{batch_id}", response_model=JournalImportBatchResponse)
def get_journal_batch(
    batch_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> JournalImportBatchResponse:
    batch = db.scalar(
        select(JournalImportBatch).where(
            JournalImportBatch.id == batch_id,
            JournalImportBatch.organization_id == ctx.organization_id,
        )
    )
    if batch is None:
        raise NotFoundError("Journal import batch not found in this organization.")
    batch = journal_service.sync_pending_ledger_job(db, batch=batch)
    return journal_service.serialize_journal_batch(db, batch=batch)


@router.patch(
    "/journals/batches/{batch_id}/configure",
    response_model=JournalImportBatchResponse,
)
def configure_journal_batch(
    batch_id: uuid.UUID,
    payload: JournalBatchConfigureRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
    llm_suggester: JournalLLMSuggester = Depends(get_journal_llm_suggester),
) -> JournalImportBatchResponse:
    batch = journal_service.reconfigure_batch(
        db, ctx=ctx, batch_id=batch_id, payload=payload, llm_suggester=llm_suggester
    )
    return journal_service.serialize_journal_batch(db, batch=batch)


@router.patch(
    "/journals/batches/{batch_id}/rows/map",
    response_model=JournalImportBatchResponse,
)
def update_journal_row_mappings(
    batch_id: uuid.UUID,
    payload: JournalRowMappingsUpdateRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> JournalImportBatchResponse:
    batch = journal_service.update_row_mappings(db, ctx=ctx, batch_id=batch_id, payload=payload)
    return journal_service.serialize_journal_batch(db, batch=batch)


@router.post(
    "/journals/batches/{batch_id}/create-missing-ledgers",
    response_model=JournalImportBatchResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_missing_journal_ledgers(
    batch_id: uuid.UUID,
    row_id: uuid.UUID | None = Query(default=None),
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> JournalImportBatchResponse:
    batch = journal_service.create_missing_journal_ledgers(
        db, ctx=ctx, batch_id=batch_id, row_id=row_id
    )
    return journal_service.serialize_journal_batch(db, batch=batch)


@router.post(
    "/journals/batches/{batch_id}/accept-suggestions",
    response_model=JournalImportBatchResponse,
)
def accept_journal_suggestions(
    batch_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> JournalImportBatchResponse:
    batch = journal_service.accept_suggested_mappings(db, ctx=ctx, batch_id=batch_id)
    return journal_service.serialize_journal_batch(db, batch=batch)


@router.post(
    "/journals/batches/{batch_id}/exclude-duplicates",
    response_model=JournalImportBatchResponse,
)
def exclude_journal_duplicates(
    batch_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> JournalImportBatchResponse:
    batch = journal_service.exclude_duplicate_rows(db, ctx=ctx, batch_id=batch_id)
    return journal_service.serialize_journal_batch(db, batch=batch)


@router.post(
    "/journals/batches/{batch_id}/generate-drafts",
    response_model=JournalImportBatchResponse,
)
def generate_journal_voucher_drafts(
    batch_id: uuid.UUID,
    payload: JournalGenerateDraftsRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> JournalImportBatchResponse:
    batch = journal_service.generate_journal_drafts(db, ctx=ctx, batch_id=batch_id, payload=payload)
    return journal_service.serialize_journal_batch(db, batch=batch)


@router.post(
    "/journals/batches/{batch_id}/reviewer-approve",
    response_model=JournalImportBatchResponse,
)
def reviewer_approve_journal_batch(
    batch_id: uuid.UUID,
    payload: TradeApprovalActionRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> JournalImportBatchResponse:
    batch = journal_service.reviewer_approve_batch(db, ctx=ctx, batch_id=batch_id, payload=payload)
    return journal_service.serialize_journal_batch(db, batch=batch)


@router.post(
    "/journals/batches/{batch_id}/checker-approve",
    response_model=JournalImportBatchResponse,
)
def checker_approve_journal_batch(
    batch_id: uuid.UUID,
    payload: TradeApprovalActionRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_APPROVE)),
    db: Session = Depends(get_db),
) -> JournalImportBatchResponse:
    effective_key = idempotency_key or f"chk-jrn-{batch_id}"
    batch = journal_service.checker_approve_and_post_batch(
        db,
        ctx=ctx,
        batch_id=batch_id,
        payload=payload,
        idempotency_key=effective_key,
    )
    return journal_service.serialize_journal_batch(db, batch=batch)


@router.post(
    "/journals/batches/{batch_id}/reject",
    response_model=JournalImportBatchResponse,
)
def reject_journal_batch(
    batch_id: uuid.UUID,
    payload: TradeApprovalActionRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> JournalImportBatchResponse:
    batch = journal_service.reject_batch(db, ctx=ctx, batch_id=batch_id, payload=payload)
    return journal_service.serialize_journal_batch(db, batch=batch)


@router.post(
    "/journals/batches/{batch_id}/sync-posting",
    response_model=JournalImportBatchResponse,
)
def sync_journal_batch_posting(
    batch_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> JournalImportBatchResponse:
    batch = journal_service.sync_batch_posting_status(db, ctx=ctx, batch_id=batch_id)
    return journal_service.serialize_journal_batch(db, batch=batch)


class MaterialIndentCreateRequest(BaseModel):
    order_number: str = Field(min_length=2, max_length=64)
    department: str = Field(min_length=2, max_length=150)
    required_by_date: dt_date
    item_description: str = Field(min_length=2, max_length=250)
    unit: str = Field(default="Nos", max_length=32)
    quantity: Decimal = Field(gt=Decimal("0"))
    estimated_unit_price: Decimal = Field(ge=Decimal("0"))


class MaterialIndentDecisionRequest(BaseModel):
    approve: bool = True


@router.get("/material-indents", response_model=list[TradeOrderResponse])
def list_material_indents(
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> list[TradeOrderRecord]:
    return list(
        db.scalars(
            select(TradeOrderRecord)
            .where(
                TradeOrderRecord.organization_id == ctx.organization_id,
                TradeOrderRecord.order_type == "material_indent",
            )
            .order_by(TradeOrderRecord.created_at.desc())
        ).all()
    )


@router.post(
    "/material-indents",
    response_model=TradeOrderResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_material_indent(
    payload: MaterialIndentCreateRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_CREATE)),
    db: Session = Depends(get_db),
) -> TradeOrderRecord:
    from app.modules.audit.service import record_audit_log
    from app.modules.documents.models import DocumentRecord, DocumentStatus, DocumentType

    doc = DocumentRecord(
        organization_id=ctx.organization_id,
        uploaded_by_user_id=ctx.user_id,
        filename=f"{payload.order_number.strip()}.json",
        content_type="application/json",
        file_size_bytes=128,
        file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
        storage_path=f"indents/{ctx.organization_id}/{uuid.uuid4().hex}.json",
        document_type=DocumentType.PURCHASE_ORDER,
        status=DocumentStatus.VALIDATED,
        extracted_data={"department": payload.department},
    )
    db.add(doc)
    db.flush()

    total = (payload.quantity * payload.estimated_unit_price).quantize(Decimal("0.0001"))
    indent = TradeOrderRecord(
        organization_id=ctx.organization_id,
        source_document_id=doc.id,
        order_type="material_indent",
        order_number=payload.order_number.strip().upper(),
        order_date=dt_date.today(),
        due_date=payload.required_by_date,
        party_name=payload.department.strip(),
        line_items=[
            {
                "description": payload.item_description.strip(),
                "unit": payload.unit.strip(),
                "quantity": f"{payload.quantity:.2f}",
                "unit_price": f"{payload.estimated_unit_price:.2f}",
            }
        ],
        total_amount=total,
        status="pending_review",
    )
    db.add(indent)
    db.flush()
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="material_indent.created",
        resource_type="trade_order",
        resource_id=indent.id,
        after_state={"order_number": indent.order_number, "total": str(total)},
    )
    db.commit()
    db.refresh(indent)
    return indent


@router.post("/material-indents/{indent_id}/decision", response_model=TradeOrderResponse)
def decide_material_indent(
    indent_id: uuid.UUID,
    payload: MaterialIndentDecisionRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_APPROVE)),
    db: Session = Depends(get_db),
) -> TradeOrderRecord:
    from app.modules.audit.service import record_audit_log

    indent = db.scalar(
        select(TradeOrderRecord).where(
            TradeOrderRecord.id == indent_id,
            TradeOrderRecord.organization_id == ctx.organization_id,
            TradeOrderRecord.order_type == "material_indent",
        )
    )
    if indent is None:
        raise NotFoundError("Material indent not found.")
    indent.status = "approved" if payload.approve else "rejected"
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="material_indent.decided",
        resource_type="trade_order",
        resource_id=indent.id,
        after_state={"status": indent.status},
    )
    db.commit()
    db.refresh(indent)
    return indent
