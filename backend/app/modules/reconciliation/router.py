"""FastAPI router for multi-tenant Bank Reconciliation and settlement orchestration."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, File, Form, Header, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import (
    Permission,
    TenantContext,
    get_current_tenant_context,
    require_permission,
)
from app.modules.reconciliation import service
from app.modules.reconciliation.models import (
    AccountingReconciliationEntry,
    BankStatementImport,
    ReconciliationMatch,
)
from app.modules.reconciliation.schemas import (
    AccountingEntryResponse,
    AutoMatchRequest,
    BankStatementImportResponse,
    ManualMatchRequest,
    MatchDecisionRequest,
    ReconciliationMatchResponse,
    ReconciliationWorkspaceResponse,
    SettlementVoucherPrepareRequest,
)

router = APIRouter(prefix="/reconciliation", tags=["reconciliation"])


@router.get("/status")
def get_module_status() -> dict[str, str]:
    return {
        "module": "reconciliation",
        "status": "active",
        "description": "Bank statement, GSTR-2B, and vendor ledger reconciliation engine.",
    }


@router.get("/workspace", response_model=ReconciliationWorkspaceResponse)
def get_reconciliation_workspace(
    statement_id: uuid.UUID | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> ReconciliationWorkspaceResponse:
    return service.get_workspace_state(db, ctx=ctx, statement_id=statement_id)


@router.get("/statements", response_model=list[BankStatementImportResponse])
def list_bank_statements(
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> list[BankStatementImportResponse]:
    stmts = list(
        db.scalars(
            select(BankStatementImport)
            .where(BankStatementImport.organization_id == ctx.organization_id)
            .order_by(BankStatementImport.created_at.desc())
        ).all()
    )
    return [service.serialize_statement(db, stmt=s) for s in stmts]


@router.post(
    "/statements/upload",
    response_model=BankStatementImportResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_bank_statement(
    file: UploadFile = File(...),
    bank_ledger_name: str | None = Form(default=None),
    tally_connection_id: uuid.UUID | None = Form(default=None),
    company_id: uuid.UUID | None = Form(default=None),
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_CREATE)),
    db: Session = Depends(get_db),
) -> BankStatementImportResponse:
    raw_bytes = await file.read()
    stmt = service.import_bank_statement(
        db,
        ctx=ctx,
        filename=file.filename or "statement.csv",
        file_bytes=raw_bytes,
        tally_connection_id=tally_connection_id,
        company_id=company_id,
        bank_ledger_name=bank_ledger_name,
    )
    return service.serialize_statement(db, stmt=stmt)


@router.post("/tally-entries/sync", response_model=list[AccountingEntryResponse])
def sync_tally_reconciliation_entries(
    tally_connection_id: uuid.UUID | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> list[AccountingReconciliationEntry]:
    return service.sync_tally_entries_for_reconciliation(
        db, ctx=ctx, tally_connection_id=tally_connection_id
    )


@router.get("/tally-entries", response_model=list[AccountingEntryResponse])
def list_tally_reconciliation_entries(
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> list[AccountingReconciliationEntry]:
    return list(
        db.scalars(
            select(AccountingReconciliationEntry)
            .where(AccountingReconciliationEntry.organization_id == ctx.organization_id)
            .order_by(AccountingReconciliationEntry.entry_date.asc())
        ).all()
    )


@router.post("/matches/auto", response_model=list[ReconciliationMatchResponse])
def run_auto_reconciliation(
    payload: AutoMatchRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> list[ReconciliationMatchResponse]:
    matches = service.run_automatic_matching(db, ctx=ctx, payload=payload)
    return [service.serialize_match(db, match=m) for m in matches]


@router.post(
    "/matches/manual",
    response_model=ReconciliationMatchResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_manual_reconciliation_match(
    payload: ManualMatchRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> ReconciliationMatchResponse:
    match = service.create_manual_match(db, ctx=ctx, payload=payload)
    return service.serialize_match(db, match=match)


@router.get("/matches", response_model=list[ReconciliationMatchResponse])
def list_reconciliation_matches(
    statement_id: uuid.UUID | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> list[ReconciliationMatchResponse]:
    stmt = select(ReconciliationMatch).where(
        ReconciliationMatch.organization_id == ctx.organization_id
    )
    if statement_id is not None:
        stmt = stmt.where(ReconciliationMatch.statement_id == statement_id)
    matches = list(db.scalars(stmt.order_by(ReconciliationMatch.created_at.desc())).all())
    return [service.serialize_match(db, match=m) for m in matches]


@router.post("/matches/{match_id}/accept", response_model=ReconciliationMatchResponse)
def accept_reconciliation_match(
    match_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> ReconciliationMatchResponse:
    match = service.accept_match(db, ctx=ctx, match_id=match_id)
    return service.serialize_match(db, match=match)


@router.post("/matches/{match_id}/reject", response_model=ReconciliationMatchResponse)
def reject_reconciliation_match(
    match_id: uuid.UUID,
    payload: MatchDecisionRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> ReconciliationMatchResponse:
    match = service.reject_match(db, ctx=ctx, match_id=match_id, payload=payload)
    return service.serialize_match(db, match=match)


@router.post(
    "/matches/{match_id}/create-missing-ledgers",
    response_model=ReconciliationMatchResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_missing_settlement_ledgers(
    match_id: uuid.UUID,
    payload: SettlementVoucherPrepareRequest | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> ReconciliationMatchResponse:
    match = service.create_missing_settlement_ledgers(
        db,
        ctx=ctx,
        match_id=match_id,
        payload=payload or SettlementVoucherPrepareRequest(),
    )
    return service.serialize_match(db, match=match)


@router.post(
    "/matches/{match_id}/prepare-settlement",
    response_model=ReconciliationMatchResponse,
)
def prepare_match_settlement_voucher(
    match_id: uuid.UUID,
    payload: SettlementVoucherPrepareRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_EDIT)),
    db: Session = Depends(get_db),
) -> ReconciliationMatchResponse:
    match = service.prepare_settlement_voucher(db, ctx=ctx, match_id=match_id, payload=payload)
    return service.serialize_match(db, match=match)


@router.post(
    "/matches/{match_id}/reviewer-approve",
    response_model=ReconciliationMatchResponse,
)
def reviewer_approve_settlement(
    match_id: uuid.UUID,
    payload: MatchDecisionRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> ReconciliationMatchResponse:
    match = service.reviewer_approve_match(db, ctx=ctx, match_id=match_id, payload=payload)
    return service.serialize_match(db, match=match)


@router.post(
    "/matches/{match_id}/checker-approve",
    response_model=ReconciliationMatchResponse,
)
def checker_approve_settlement(
    match_id: uuid.UUID,
    payload: MatchDecisionRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_APPROVE)),
    db: Session = Depends(get_db),
) -> ReconciliationMatchResponse:
    effective_key = idempotency_key or f"chk-recon-{match_id}"
    match = service.checker_approve_and_post_match(
        db, ctx=ctx, match_id=match_id, payload=payload, idempotency_key=effective_key
    )
    return service.serialize_match(db, match=match)


@router.post("/matches/{match_id}/sync-posting", response_model=ReconciliationMatchResponse)
def sync_settlement_posting_result(
    match_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> ReconciliationMatchResponse:
    match = service.sync_match_posting_status(db, ctx=ctx, match_id=match_id)
    return service.serialize_match(db, match=match)
