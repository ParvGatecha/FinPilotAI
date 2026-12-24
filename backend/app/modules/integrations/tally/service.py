"""Domain service for Tally Prime connection registration, sync jobs, vouchers, and agent API."""

import hashlib
import secrets
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from fastapi import status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import set_rls_context
from app.core.exceptions import AppError, ConflictError, NotFoundError, UnauthorizedError
from app.core.financial import round_money
from app.core.idempotency import IdempotencyRecord, compute_request_hash, lookup_idempotent_response
from app.core.logging import organization_id_ctx
from app.core.security import TenantContext
from app.modules.approvals.models import ApprovalRequest, ApprovalStatus
from app.modules.audit.service import record_audit_log
from app.modules.integrations.models import (
    VOUCHER_TYPE_TO_COMMAND,
    TallyCommandType,
    TallyConnection,
    TallyConnectionStatus,
    TallyIntegrationLog,
    TallyJobStatus,
    TallyMasterRecord,
    TallySyncJob,
    TallyVoucher,
    TallyVoucherPostingStatus,
    TallyVoucherType,
)
from app.modules.integrations.tally.schemas import (
    AgentHeartbeatRequest,
    AgentJobResultRequest,
    TallyConnectionCreate,
    TallyConnectionCreatedResponse,
    TallyConnectionResponse,
    TallyReadJobRequest,
    TallySyncJobResponse,
    TallyVoucherApprovalDecision,
    TallyVoucherDraftCreate,
    TallyVoucherEntryInput,
)
from app.modules.integrations.tally.validator import (
    validate_approval_for_posting,
    validate_voucher_payload,
)
from app.modules.integrations.tally.xml_codec import (
    READ_OPERATION_REPORTS,
    build_ledger_import_xml,
    build_read_request_xml,
    build_voucher_import_xml,
    parse_tally_import_response_xml,
    parse_tally_read_xml,
)
from app.modules.organizations.models import Company, Organization


def _hash_agent_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def write_integration_log(
    db: Session,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    event_type: str,
    message: str,
    level: str = "INFO",
    job_id: uuid.UUID | None = None,
    operation: str | None = None,
    duration_ms: int | None = None,
    details: dict[str, Any] | None = None,
) -> TallyIntegrationLog:
    entry = TallyIntegrationLog(
        organization_id=organization_id,
        connection_id=connection_id,
        job_id=job_id,
        level=level,
        event_type=event_type,
        operation=operation,
        message=message,
        duration_ms=duration_ms,
        details=details,
    )
    db.add(entry)
    return entry


def authenticate_tally_agent(
    db: Session,
    *,
    connection_id_header: str | None,
    agent_token_header: str | None,
) -> TallyConnection:
    """Authenticate an outbound local Tally agent via hashed token and bind RLS context."""
    if not connection_id_header or not agent_token_header:
        raise UnauthorizedError("Missing Tally agent authentication headers.")
    try:
        conn_id = uuid.UUID(connection_id_header)
    except ValueError as exc:
        raise UnauthorizedError("Malformed X-Tally-Connection-ID header.") from exc

    token_hash = _hash_agent_token(agent_token_header.strip())
    conn = db.scalar(
        select(TallyConnection).where(
            TallyConnection.id == conn_id,
            TallyConnection.agent_token_hash == token_hash,
            TallyConnection.is_active.is_(True),
        )
    )
    if conn is None or conn.status == TallyConnectionStatus.REVOKED:
        raise UnauthorizedError("Invalid or revoked Tally agent credentials.")

    org = db.scalar(
        select(Organization).where(
            Organization.id == conn.organization_id,
            Organization.is_active.is_(True),
        )
    )
    if org is None:
        raise UnauthorizedError("Organization for Tally connection is inactive.")

    set_rls_context(db, organization_id=conn.organization_id)
    organization_id_ctx.set(str(conn.organization_id))
    return conn


def register_connection(
    db: Session,
    *,
    ctx: TenantContext,
    payload: TallyConnectionCreate,
) -> TallyConnectionCreatedResponse:
    if payload.company_id is not None:
        company = db.scalar(
            select(Company).where(
                Company.id == payload.company_id,
                Company.organization_id == ctx.organization_id,
            )
        )
        if company is None:
            raise NotFoundError("Company not found in this organization.")

    raw_token = f"fpt_{secrets.token_urlsafe(32)}"
    conn = TallyConnection(
        organization_id=ctx.organization_id,
        company_id=payload.company_id,
        name=payload.name.strip(),
        tally_company_name=(
            payload.tally_company_name.strip() if payload.tally_company_name else None
        ),
        agent_token_hash=_hash_agent_token(raw_token),
        token_prefix=raw_token[:10],
        status=TallyConnectionStatus.REGISTERED,
    )
    db.add(conn)
    db.flush()

    write_integration_log(
        db,
        organization_id=ctx.organization_id,
        connection_id=conn.id,
        event_type="connection.registered",
        message=f"Registered Tally connection '{conn.name}'.",
    )
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="tally_connection.registered",
        resource_type="tally_connection",
        resource_id=conn.id,
        after_state={"name": conn.name, "token_prefix": conn.token_prefix},
    )
    db.commit()
    db.refresh(conn)
    return TallyConnectionCreatedResponse(
        connection=TallyConnectionResponse.model_validate(conn),
        agent_token=raw_token,
    )


def list_connections(db: Session, *, ctx: TenantContext) -> list[TallyConnection]:
    return list(
        db.scalars(
            select(TallyConnection)
            .where(TallyConnection.organization_id == ctx.organization_id)
            .order_by(TallyConnection.created_at.desc())
        ).all()
    )


def get_connection_for_org(
    db: Session,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
) -> TallyConnection:
    conn = db.scalar(
        select(TallyConnection).where(
            TallyConnection.id == connection_id,
            TallyConnection.organization_id == organization_id,
        )
    )
    if conn is None:
        raise NotFoundError("Tally connection not found in this organization.")
    return conn


def revoke_connection(
    db: Session,
    *,
    ctx: TenantContext,
    connection_id: uuid.UUID,
) -> TallyConnection:
    conn = get_connection_for_org(
        db, organization_id=ctx.organization_id, connection_id=connection_id
    )
    conn.status = TallyConnectionStatus.REVOKED
    conn.is_active = False
    write_integration_log(
        db,
        organization_id=ctx.organization_id,
        connection_id=conn.id,
        level="WARNING",
        event_type="connection.revoked",
        message="Tally connection revoked.",
    )
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="tally_connection.revoked",
        resource_type="tally_connection",
        resource_id=conn.id,
    )
    db.commit()
    db.refresh(conn)
    return conn


def queue_read_job(
    db: Session,
    *,
    ctx: TenantContext,
    payload: TallyReadJobRequest,
) -> TallySyncJob:
    if payload.operation not in READ_OPERATION_REPORTS:
        raise AppError(
            message=f"Operation '{payload.operation.value}' is not a permitted read operation.",
            code="TALLY_INVALID_READ_OPERATION",
            status_code=400,
        )

    conn = get_connection_for_org(
        db, organization_id=ctx.organization_id, connection_id=payload.connection_id
    )
    if not conn.is_active:
        raise ConflictError("Tally connection is revoked or inactive.")

    xml_payload = build_read_request_xml(
        payload.operation,
        company_name=conn.tally_company_name,
        from_date=payload.from_date,
        to_date=payload.to_date,
    )
    job = TallySyncJob(
        organization_id=ctx.organization_id,
        connection_id=conn.id,
        operation=payload.operation,
        direction="read",
        status=TallyJobStatus.QUEUED,
        request_payload=payload.model_dump(mode="json"),
        xml_payload=xml_payload,
        created_by_user_id=ctx.user_id,
    )
    db.add(job)
    db.flush()
    write_integration_log(
        db,
        organization_id=ctx.organization_id,
        connection_id=conn.id,
        job_id=job.id,
        event_type="job.queued",
        operation=payload.operation.value,
        message=f"Queued read operation {payload.operation.value}.",
    )
    db.commit()
    db.refresh(job)
    return job


def create_draft_voucher(
    db: Session,
    *,
    ctx: TenantContext,
    payload: TallyVoucherDraftCreate,
) -> TallyVoucher:
    conn = get_connection_for_org(
        db, organization_id=ctx.organization_id, connection_id=payload.connection_id
    )
    validate_voucher_payload(
        db,
        organization_id=ctx.organization_id,
        connection_id=conn.id,
        payload=payload,
    )

    entries_json = [
        {
            "ledger_name": item.ledger_name.strip(),
            "amount": str(round_money(item.amount)),
            "is_debit": item.is_debit,
            "gst_rate": str(item.gst_rate) if item.gst_rate is not None else None,
            "hsn_sac": item.hsn_sac,
        }
        for item in payload.entries
    ]

    voucher = TallyVoucher(
        organization_id=ctx.organization_id,
        connection_id=conn.id,
        company_id=payload.company_id or conn.company_id,
        direction="outbound",
        voucher_type=payload.voucher_type,
        external_reference=payload.external_reference.strip(),
        voucher_date=payload.voucher_date,
        party_ledger_name=payload.party_ledger_name.strip() if payload.party_ledger_name else None,
        narration=payload.narration.strip() if payload.narration else None,
        total_amount=round_money(payload.total_amount),
        gst_applicable=payload.gst_applicable,
        party_gstin=payload.party_gstin.strip().upper() if payload.party_gstin else None,
        place_of_supply=payload.place_of_supply.strip() if payload.place_of_supply else None,
        cgst_amount=round_money(payload.cgst_amount),
        sgst_amount=round_money(payload.sgst_amount),
        igst_amount=round_money(payload.igst_amount),
        entries=entries_json,
        posting_status=(
            TallyVoucherPostingStatus.PENDING_APPROVAL
            if payload.request_approval
            else TallyVoucherPostingStatus.DRAFT
        ),
    )
    db.add(voucher)
    db.flush()

    if payload.request_approval:
        approval = ApprovalRequest(
            organization_id=ctx.organization_id,
            resource_type="tally_voucher",
            resource_id=voucher.id,
            status=ApprovalStatus.PENDING,
            requested_by_user_id=ctx.user_id,
            amount=voucher.total_amount,
            currency="INR",
            notes=f"Tally {voucher.voucher_type.value} voucher ({voucher.external_reference})",
        )
        db.add(approval)
        db.flush()
        voucher.approval_request_id = approval.id

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="tally_voucher.draft_created",
        resource_type="tally_voucher",
        resource_id=voucher.id,
        after_state={
            "external_reference": voucher.external_reference,
            "voucher_type": voucher.voucher_type.value,
            "posting_status": voucher.posting_status.value,
        },
    )
    db.commit()
    db.refresh(voucher)
    return voucher


def decide_voucher_approval(
    db: Session,
    *,
    ctx: TenantContext,
    voucher_id: uuid.UUID,
    decision: TallyVoucherApprovalDecision,
) -> TallyVoucher:
    voucher = db.scalar(
        select(TallyVoucher).where(
            TallyVoucher.id == voucher_id,
            TallyVoucher.organization_id == ctx.organization_id,
        )
    )
    if voucher is None:
        raise NotFoundError("Tally voucher not found in this organization.")

    approval = (
        db.scalar(
            select(ApprovalRequest).where(
                ApprovalRequest.id == voucher.approval_request_id,
                ApprovalRequest.organization_id == ctx.organization_id,
            )
        )
        if voucher.approval_request_id
        else None
    )
    if approval is None:
        approval = ApprovalRequest(
            organization_id=ctx.organization_id,
            resource_type="tally_voucher",
            resource_id=voucher.id,
            status=ApprovalStatus.PENDING,
            requested_by_user_id=ctx.user_id,
            amount=voucher.total_amount,
            currency="INR",
        )
        db.add(approval)
        db.flush()
        voucher.approval_request_id = approval.id

    if approval.status != ApprovalStatus.PENDING:
        raise ConflictError(f"Approval request is already '{approval.status.value}'.")

    approval.status = ApprovalStatus.APPROVED if decision.approve else ApprovalStatus.REJECTED
    approval.reviewed_by_user_id = ctx.user_id
    approval.reviewed_at = datetime.now(UTC)
    if decision.notes:
        approval.notes = decision.notes

    voucher.posting_status = (
        TallyVoucherPostingStatus.APPROVED if decision.approve else TallyVoucherPostingStatus.FAILED
    )

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="tally_voucher.approval_decided",
        resource_type="tally_voucher",
        resource_id=voucher.id,
        after_state={"approved": decision.approve, "approval_id": str(approval.id)},
    )
    db.commit()
    db.refresh(voucher)
    return voucher


def queue_approved_voucher_post(
    db: Session,
    *,
    ctx: TenantContext,
    voucher_id: uuid.UUID,
    approval_request_id: uuid.UUID,
    idempotency_key: str | None,
) -> tuple[TallySyncJob, int]:
    if not idempotency_key or not idempotency_key.strip():
        raise AppError(
            message="Idempotency-Key header is required to queue voucher posting.",
            code="IDEMPOTENCY_KEY_REQUIRED",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    clean_key = idempotency_key.strip()
    endpoint = f"/api/v1/integrations/tally/vouchers/{voucher_id}/queue-post"
    req_hash = compute_request_hash(
        {"voucher_id": str(voucher_id), "approval_request_id": str(approval_request_id)}
    )

    cached = lookup_idempotent_response(
        db,
        organization_id=ctx.organization_id,
        endpoint=endpoint,
        idempotency_key=clean_key,
        request_hash=req_hash,
    )
    if cached is not None:
        existing_job_id = uuid.UUID(str(cached.response_body["id"]))
        existing_job = db.scalar(
            select(TallySyncJob).where(
                TallySyncJob.id == existing_job_id,
                TallySyncJob.organization_id == ctx.organization_id,
            )
        )
        if existing_job is not None:
            return existing_job, cached.response_status

    voucher = db.scalar(
        select(TallyVoucher).where(
            TallyVoucher.id == voucher_id,
            TallyVoucher.organization_id == ctx.organization_id,
            TallyVoucher.direction == "outbound",
        )
    )
    if voucher is None:
        raise NotFoundError("Outbound Tally voucher not found in this organization.")

    conn = get_connection_for_org(
        db, organization_id=ctx.organization_id, connection_id=voucher.connection_id
    )
    if not conn.is_active:
        raise ConflictError("Tally connection is inactive or revoked.")

    validate_approval_for_posting(
        db,
        organization_id=ctx.organization_id,
        voucher=voucher,
        approval_request_id=approval_request_id,
    )

    revalidation_payload = TallyVoucherDraftCreate(
        connection_id=voucher.connection_id,
        company_id=voucher.company_id,
        voucher_type=voucher.voucher_type,
        external_reference=voucher.external_reference,
        voucher_date=voucher.voucher_date,
        party_ledger_name=voucher.party_ledger_name,
        narration=voucher.narration,
        total_amount=voucher.total_amount,
        gst_applicable=voucher.gst_applicable,
        party_gstin=voucher.party_gstin,
        place_of_supply=voucher.place_of_supply,
        cgst_amount=voucher.cgst_amount,
        sgst_amount=voucher.sgst_amount,
        igst_amount=voucher.igst_amount,
        entries=[TallyVoucherEntryInput(**entry) for entry in voucher.entries],
    )
    validate_voucher_payload(
        db,
        organization_id=ctx.organization_id,
        connection_id=conn.id,
        payload=revalidation_payload,
        exclude_voucher_id=voucher.id,
    )

    from app.modules.accounting.models import TradeTransaction

    linked_trade = db.scalar(
        select(TradeTransaction).where(
            TradeTransaction.organization_id == ctx.organization_id,
            TradeTransaction.tally_voucher_id == voucher.id,
        )
    )
    command = VOUCHER_TYPE_TO_COMMAND[voucher.voucher_type]
    xml_payload = build_voucher_import_xml(
        voucher_type=voucher.voucher_type,
        voucher_date=voucher.voucher_date,
        external_reference=voucher.external_reference,
        entries=voucher.entries,
        company_name=conn.tally_company_name,
        party_ledger_name=voucher.party_ledger_name,
        narration=voucher.narration,
        place_of_supply=voucher.place_of_supply,
        party_gstin=voucher.party_gstin,
        idempotency_key=clean_key,
        inventory_items=linked_trade.matched_stock_items if linked_trade else None,
        base_ledger_name=linked_trade.suggested_base_ledger if linked_trade else None,
    )

    job = TallySyncJob(
        organization_id=ctx.organization_id,
        connection_id=conn.id,
        operation=command,
        direction="write",
        status=TallyJobStatus.QUEUED,
        idempotency_key=clean_key,
        external_reference=voucher.external_reference,
        approval_request_id=approval_request_id,
        voucher_id=voucher.id,
        request_payload={
            "voucher_id": str(voucher.id),
            "external_reference": voucher.external_reference,
            "voucher_type": voucher.voucher_type.value,
        },
        xml_payload=xml_payload,
        created_by_user_id=ctx.user_id,
    )
    db.add(job)
    db.flush()

    voucher.posting_status = TallyVoucherPostingStatus.QUEUED
    voucher.idempotency_key = clean_key

    job_response = TallySyncJobResponse.model_validate(job).model_dump(mode="json")
    db.add(
        IdempotencyRecord(
            organization_id=ctx.organization_id,
            endpoint=endpoint,
            idempotency_key=clean_key,
            request_hash=req_hash,
            response_status=status.HTTP_201_CREATED,
            response_body={"id": str(job.id), "job": job_response},
        )
    )
    write_integration_log(
        db,
        organization_id=ctx.organization_id,
        connection_id=conn.id,
        job_id=job.id,
        event_type="voucher.queued_for_posting",
        operation=command.value,
        message=f"Queued approved voucher '{voucher.external_reference}' for Tally posting.",
    )
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="tally_voucher.queued_for_posting",
        resource_type="tally_voucher",
        resource_id=voucher.id,
        after_state={"job_id": str(job.id), "idempotency_key": clean_key},
    )
    db.commit()
    db.refresh(job)
    return job, status.HTTP_201_CREATED


def record_agent_heartbeat(
    db: Session,
    *,
    conn: TallyConnection,
    payload: AgentHeartbeatRequest,
) -> TallyConnection:
    conn.last_heartbeat_at = datetime.now(UTC)
    if payload.agent_hostname:
        conn.agent_hostname = payload.agent_hostname.strip()
    if payload.tally_company_name:
        conn.tally_company_name = payload.tally_company_name.strip()
    if payload.tally_company_guid:
        conn.tally_company_guid = payload.tally_company_guid.strip()
    if payload.tally_version:
        conn.tally_version = payload.tally_version.strip()

    if payload.tally_reachable:
        conn.status = TallyConnectionStatus.ONLINE
        conn.last_error = None
    else:
        conn.status = TallyConnectionStatus.DEGRADED
        conn.last_error = payload.error_message or "Local Tally HTTP/XML interface unreachable."

    write_integration_log(
        db,
        organization_id=conn.organization_id,
        connection_id=conn.id,
        level="INFO" if payload.tally_reachable else "WARNING",
        event_type="agent.heartbeat",
        message=(
            f"Agent heartbeat online (company: {conn.tally_company_name or 'unidentified'})."
            if payload.tally_reachable
            else f"Agent heartbeat degraded: {conn.last_error}"
        ),
        details={"tally_reachable": payload.tally_reachable},
    )
    db.commit()
    db.refresh(conn)
    return conn


def queue_ledger_creation_job(
    db: Session,
    *,
    ctx: TenantContext,
    connection_id: uuid.UUID,
    ledgers: list[dict[str, Any]],
    stock_items: list[dict[str, Any]] | None = None,
    transaction_id: uuid.UUID | None = None,
    journal_batch_id: uuid.UUID | None = None,
    reconciliation_match_id: uuid.UUID | None = None,
    idempotency_key: str | None = None,
) -> TallySyncJob:
    """Queue an approved All Masters XML job to create missing ledgers & items in TallyPrime."""
    conn = get_connection_for_org(
        db, organization_id=ctx.organization_id, connection_id=connection_id
    )
    if not conn.is_active:
        raise ConflictError("Tally connection is inactive or revoked.")
    if not conn.tally_company_name:
        raise ConflictError(
            "No company is open in TallyPrime yet. Create or open a Company in TallyPrime "
            "first, wait 5 seconds for heartbeat sync, then retry."
        )

    existing_names = {
        m.name.strip().lower()
        for m in db.scalars(
            select(TallyMasterRecord).where(
                TallyMasterRecord.organization_id == ctx.organization_id,
                TallyMasterRecord.connection_id == conn.id,
                TallyMasterRecord.master_type == "ledger",
            )
        ).all()
    }
    to_create: list[dict[str, Any]] = []
    seen_lower: set[str] = set()
    for item in ledgers:
        clean_name = str(item["name"]).strip()
        key = clean_name.lower()
        if not clean_name or key in existing_names or key in seen_lower:
            continue
        seen_lower.add(key)
        to_create.append(
            {
                "name": clean_name,
                "parent_name": str(item["parent_name"]).strip(),
                "gstin": str(item.get("gstin") or "").strip().upper() or None,
                "tax_duty_head": str(item.get("tax_duty_head") or "").strip() or None,
            }
        )

    existing_stock_names = {
        m.name.strip().lower()
        for m in db.scalars(
            select(TallyMasterRecord).where(
                TallyMasterRecord.organization_id == ctx.organization_id,
                TallyMasterRecord.connection_id == conn.id,
                TallyMasterRecord.master_type == "stock_item",
            )
        ).all()
    }
    items_to_create: list[dict[str, Any]] = []
    seen_stock: set[str] = set()
    for s_item in stock_items or []:
        clean_sname = str(s_item["name"]).strip()
        s_key = clean_sname.lower()
        if not clean_sname or s_key in existing_stock_names or s_key in seen_stock:
            continue
        seen_stock.add(s_key)
        items_to_create.append(
            {
                "name": clean_sname,
                "unit": str(s_item.get("unit") or "Nos").strip() or "Nos",
                "hsn_sac": str(s_item.get("hsn_sac") or "").strip() or None,
            }
        )

    if not to_create and not items_to_create:
        raise ConflictError("All specified masters already exist in synced Tally masters.")

    clean_key = (idempotency_key or f"create-ledgers-{uuid.uuid4().hex}").strip()
    xml_payload = build_ledger_import_xml(
        ledgers=to_create,
        stock_items=items_to_create or None,
        company_name=conn.tally_company_name,
    )
    approval = ApprovalRequest(
        organization_id=ctx.organization_id,
        resource_type="tally_master_ledger",
        resource_id=transaction_id or journal_batch_id or reconciliation_match_id or conn.id,
        status=ApprovalStatus.APPROVED,
        requested_by_user_id=ctx.user_id,
        reviewed_by_user_id=ctx.user_id,
        reviewed_at=datetime.now(UTC),
        amount=Decimal("0.00"),
        currency="INR",
        notes=(
            f"Create {len(to_create)} ledger(s) and {len(items_to_create)} item(s) "
            f"in Tally ({conn.tally_company_name})"
        ),
    )
    db.add(approval)
    db.flush()

    req_payload: dict[str, Any] = {"ledgers": to_create, "stock_items": items_to_create}
    if transaction_id is not None:
        req_payload["transaction_id"] = str(transaction_id)
    if journal_batch_id is not None:
        req_payload["journal_batch_id"] = str(journal_batch_id)
    if reconciliation_match_id is not None:
        req_payload["reconciliation_match_id"] = str(reconciliation_match_id)

    job = TallySyncJob(
        organization_id=ctx.organization_id,
        connection_id=conn.id,
        operation=TallyCommandType.CREATE_LEDGER,
        direction="write",
        status=TallyJobStatus.QUEUED,
        idempotency_key=clean_key,
        external_reference=(
            "MASTER-SYNC-"
            f"{str(transaction_id or journal_batch_id or reconciliation_match_id or conn.id)[:8]}"
        ),
        approval_request_id=approval.id,
        request_payload=req_payload,
        xml_payload=xml_payload,
        created_by_user_id=ctx.user_id,
    )
    db.add(job)
    db.flush()
    write_integration_log(
        db,
        organization_id=ctx.organization_id,
        connection_id=conn.id,
        job_id=job.id,
        event_type="ledger.queued_for_creation",
        operation=TallyCommandType.CREATE_LEDGER.value,
        message=(
            f"Queued creation of {len(to_create)} ledger(s) and {len(items_to_create)} item(s) "
            f"in '{conn.tally_company_name}'."
        ),
        details={
            "ledgers": [item["name"] for item in to_create],
            "stock_items": [item["name"] for item in items_to_create],
        },
    )
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="tally_ledger.queued_for_creation",
        resource_type="tally_sync_job",
        resource_id=job.id,
        after_state={
            "ledgers": to_create,
            "stock_items": items_to_create,
            "company": conn.tally_company_name,
        },
    )
    db.commit()
    db.refresh(job)
    return job


def claim_next_agent_job(db: Session, *, conn: TallyConnection) -> TallySyncJob | None:
    job = db.scalar(
        select(TallySyncJob)
        .where(
            TallySyncJob.organization_id == conn.organization_id,
            TallySyncJob.connection_id == conn.id,
            TallySyncJob.status == TallyJobStatus.QUEUED,
        )
        .order_by(TallySyncJob.created_at.asc())
        .limit(1)
    )
    if job is None:
        return None

    # Critical safety re-check before dispatching a write job to the local agent
    if job.direction == "write":
        if job.approval_request_id is None:
            job.status = TallyJobStatus.FAILED
            job.error_message = "Write job rejected: missing approval reference."
            db.commit()
            return None
        if job.operation == TallyCommandType.CREATE_LEDGER:
            approval = db.scalar(
                select(ApprovalRequest).where(
                    ApprovalRequest.id == job.approval_request_id,
                    ApprovalRequest.organization_id == conn.organization_id,
                    ApprovalRequest.status == ApprovalStatus.APPROVED,
                )
            )
            if approval is None:
                job.status = TallyJobStatus.FAILED
                job.error_message = "Master creation write job rejected: approval missing."
                db.commit()
                return None
        else:
            if job.voucher_id is None:
                job.status = TallyJobStatus.FAILED
                job.error_message = "Write job rejected: missing voucher reference."
                db.commit()
                return None
            voucher = db.scalar(select(TallyVoucher).where(TallyVoucher.id == job.voucher_id))
            if voucher is None:
                job.status = TallyJobStatus.FAILED
                job.error_message = "Write job rejected: voucher missing."
                db.commit()
                return None
            validate_approval_for_posting(
                db,
                organization_id=conn.organization_id,
                voucher=voucher,
                approval_request_id=job.approval_request_id,
            )

    job.status = TallyJobStatus.DISPATCHED
    job.dispatched_at = datetime.now(UTC)
    job.attempts += 1
    db.commit()
    db.refresh(job)
    return job


def _upsert_master_record(
    db: Session,
    *,
    conn: TallyConnection,
    master_type: str,
    name: str,
    parent_name: str | None = None,
    guid: str | None = None,
    gstin: str | None = None,
    is_revenue: bool | None = None,
    opening_balance: Decimal = Decimal("0.0000"),
    raw_data: dict[str, Any] | None = None,
) -> None:
    existing = db.scalar(
        select(TallyMasterRecord).where(
            TallyMasterRecord.connection_id == conn.id,
            TallyMasterRecord.master_type == master_type,
            TallyMasterRecord.name == name,
        )
    )
    now = datetime.now(UTC)
    if existing is None:
        db.add(
            TallyMasterRecord(
                organization_id=conn.organization_id,
                connection_id=conn.id,
                master_type=master_type,
                name=name,
                parent_name=parent_name,
                guid=guid,
                gstin=gstin,
                is_revenue=is_revenue,
                opening_balance=opening_balance,
                raw_data=raw_data,
                synced_at=now,
            )
        )
    else:
        existing.parent_name = parent_name
        existing.guid = guid
        existing.gstin = gstin
        existing.is_revenue = is_revenue
        existing.opening_balance = opening_balance
        existing.raw_data = raw_data
        existing.synced_at = now


def _parse_tally_date(raw: str) -> date:
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) == 8:
        return date(int(digits[:4]), int(digits[4:6]), int(digits[6:8]))
    return date.today()


def submit_agent_job_result(
    db: Session,
    *,
    conn: TallyConnection,
    job_id: uuid.UUID,
    payload: AgentJobResultRequest,
) -> TallySyncJob:
    job = db.scalar(
        select(TallySyncJob).where(
            TallySyncJob.id == job_id,
            TallySyncJob.organization_id == conn.organization_id,
            TallySyncJob.connection_id == conn.id,
        )
    )
    if job is None:
        raise NotFoundError("Sync job not found for this Tally connection.")

    job.attempts = max(job.attempts, payload.attempts_used)
    job.completed_at = datetime.now(UTC)

    parsed: dict[str, Any] = payload.parsed_result or {}
    if payload.raw_xml_response and not parsed:
        if job.direction == "read":
            parsed = parse_tally_read_xml(job.operation, payload.raw_xml_response)
        else:
            parsed = parse_tally_import_response_xml(payload.raw_xml_response)

    if not payload.success or (job.direction == "write" and parsed.get("success") is False):
        job.status = TallyJobStatus.FAILED
        exception_count = int(parsed.get("exceptions") or 0)
        fallback_error = (
            f"TallyPrime logged {exception_count} import exception(s) and created 0 records. "
            "Check TallyPrime > Alt+O > Exceptions."
            if exception_count > 0
            else "Tally execution failed."
        )
        job.error_message = (
            payload.error_message or str(parsed.get("line_error") or "") or fallback_error
        )
        job.result_payload = parsed or None
        if job.voucher_id:
            voucher = db.scalar(select(TallyVoucher).where(TallyVoucher.id == job.voucher_id))
            if voucher is not None:
                voucher.posting_status = TallyVoucherPostingStatus.FAILED
            from app.modules.accounting.models import (
                JournalBatchStatus,
                JournalDraftVoucher,
                JournalImportBatch,
                TradeTransaction,
                TradeTransactionStatus,
            )

            linked_tx = db.scalar(
                select(TradeTransaction).where(TradeTransaction.tally_voucher_id == job.voucher_id)
            )
            if linked_tx is not None:
                linked_tx.status = TradeTransactionStatus.FAILED
                linked_tx.posting_result = {"status": "failed", "error": job.error_message}
            j_draft = db.scalar(
                select(JournalDraftVoucher).where(
                    JournalDraftVoucher.tally_voucher_id == job.voucher_id
                )
            )
            if j_draft is not None:
                j_draft.status = JournalBatchStatus.FAILED
                j_draft.posting_result = {"status": "failed", "error": job.error_message}
                j_batch = db.scalar(
                    select(JournalImportBatch).where(JournalImportBatch.id == j_draft.batch_id)
                )
                if j_batch is not None:
                    j_batch.status = JournalBatchStatus.FAILED
            from app.modules.reconciliation.models import (
                ReconciliationMatch,
                ReconciliationMatchStatus,
            )

            recon_m = db.scalar(
                select(ReconciliationMatch).where(
                    ReconciliationMatch.tally_voucher_id == job.voucher_id
                )
            )
            if recon_m is not None:
                recon_m.status = ReconciliationMatchStatus.FAILED
                recon_m.posting_result = {"status": "failed", "error": job.error_message}
            from app.modules.work_orders.models import (
                WorkOrderBillingRecord,
                WorkOrderBillingStatus,
            )

            wo_bill = db.scalar(
                select(WorkOrderBillingRecord).where(
                    WorkOrderBillingRecord.tally_voucher_id == job.voucher_id
                )
            )
            if wo_bill is not None:
                wo_bill.status = WorkOrderBillingStatus.FAILED
                wo_bill.posting_result = {"status": "failed", "error": job.error_message}
        elif job.operation == TallyCommandType.CREATE_LEDGER:
            tx_id_str = (job.request_payload or {}).get("transaction_id")
            if tx_id_str:
                from app.modules.accounting.models import TradeTransaction

                linked_tx = db.scalar(
                    select(TradeTransaction).where(
                        TradeTransaction.id == uuid.UUID(str(tx_id_str)),
                        TradeTransaction.organization_id == conn.organization_id,
                    )
                )
                if linked_tx is not None:
                    linked_tx.posting_result = {
                        "status": "ledger_creation_failed",
                        "error": job.error_message,
                    }
            batch_id_str = (job.request_payload or {}).get("journal_batch_id")
            if batch_id_str:
                from app.modules.accounting.models import JournalImportBatch

                linked_batch = db.scalar(
                    select(JournalImportBatch).where(
                        JournalImportBatch.id == uuid.UUID(str(batch_id_str)),
                        JournalImportBatch.organization_id == conn.organization_id,
                    )
                )
                if linked_batch is not None:
                    report = dict(linked_batch.validation_report or {})
                    report["ledger_creation_status"] = "ledger_creation_failed"
                    report["ledger_creation_error"] = job.error_message
                    linked_batch.validation_report = report
            match_id_str = (job.request_payload or {}).get("reconciliation_match_id")
            if match_id_str:
                from app.modules.reconciliation.models import ReconciliationMatch

                linked_match = db.scalar(
                    select(ReconciliationMatch).where(
                        ReconciliationMatch.id == uuid.UUID(str(match_id_str)),
                        ReconciliationMatch.organization_id == conn.organization_id,
                    )
                )
                if linked_match is not None:
                    expl = dict(linked_match.explanation or {})
                    expl["ledger_creation_status"] = "failed"
                    expl["ledger_creation_error"] = job.error_message
                    linked_match.explanation = expl
        write_integration_log(
            db,
            organization_id=conn.organization_id,
            connection_id=conn.id,
            job_id=job.id,
            level="ERROR",
            event_type="job.failed",
            operation=job.operation.value,
            message=job.error_message,
            duration_ms=payload.duration_ms,
            details=parsed or None,
        )
        db.commit()
        db.refresh(job)
        return job

    # Persist read results or update posted voucher status
    if job.direction == "read":
        for comp in parsed.get("companies", []):
            name = str(comp["name"])
            _upsert_master_record(
                db,
                conn=conn,
                master_type="company",
                name=name,
                guid=comp.get("guid"),
                raw_data=comp,
            )
            if not conn.tally_company_name:
                conn.tally_company_name = name
                conn.tally_company_guid = comp.get("guid")
            if comp.get("tally_version"):
                conn.tally_version = str(comp["tally_version"])

        for grp in parsed.get("groups", []):
            _upsert_master_record(
                db,
                conn=conn,
                master_type="group",
                name=str(grp["name"]),
                parent_name=grp.get("parent_name"),
                guid=grp.get("guid"),
                is_revenue=grp.get("is_revenue"),
                raw_data=grp,
            )

        for ledger in parsed.get("ledgers", []):
            _upsert_master_record(
                db,
                conn=conn,
                master_type="ledger",
                name=str(ledger["name"]),
                parent_name=ledger.get("parent_name"),
                guid=ledger.get("guid"),
                gstin=ledger.get("gstin"),
                opening_balance=Decimal(str(ledger.get("opening_balance") or "0")),
                raw_data=ledger,
            )

        for item in parsed.get("stock_items", []):
            _upsert_master_record(
                db,
                conn=conn,
                master_type="stock_item",
                name=str(item["name"]),
                parent_name=item.get("parent_name"),
                guid=item.get("guid"),
                raw_data=item,
            )

        for vch in parsed.get("vouchers", []):
            ext_ref = str(vch.get("external_reference") or vch.get("guid") or uuid.uuid4().hex[:12])
            existing_vch = db.scalar(
                select(TallyVoucher).where(
                    TallyVoucher.organization_id == conn.organization_id,
                    TallyVoucher.connection_id == conn.id,
                    TallyVoucher.direction == "inbound",
                    TallyVoucher.external_reference == ext_ref,
                )
            )
            entries = vch.get("entries") or []
            total_amt = sum(
                (Decimal(str(e["amount"])) for e in entries if e.get("is_debit")),
                Decimal("0.00"),
            )
            vch_type_str = str(vch.get("voucher_type") or "Sales")
            try:
                vch_type = TallyVoucherType(vch_type_str)
            except ValueError:
                vch_type = TallyVoucherType.JOURNAL
            if existing_vch is None:
                db.add(
                    TallyVoucher(
                        organization_id=conn.organization_id,
                        connection_id=conn.id,
                        company_id=conn.company_id,
                        direction="inbound",
                        voucher_type=vch_type,
                        voucher_number=vch.get("voucher_number"),
                        external_reference=ext_ref,
                        voucher_date=_parse_tally_date(str(vch.get("voucher_date") or "")),
                        party_ledger_name=vch.get("party_ledger_name"),
                        narration=vch.get("narration"),
                        total_amount=round_money(total_amt if total_amt > 0 else Decimal("0.00")),
                        entries=entries,
                        posting_status=TallyVoucherPostingStatus.SYNCED,
                        tally_guid=vch.get("guid"),
                    )
                )
    elif job.operation == TallyCommandType.CREATE_LEDGER:
        for item in (job.request_payload or {}).get("ledgers", []):
            _upsert_master_record(
                db,
                conn=conn,
                master_type="ledger",
                name=str(item["name"]),
                parent_name=item.get("parent_name"),
                gstin=item.get("gstin"),
                raw_data={"source": "finpilot_created", **item},
            )
        for s_item in (job.request_payload or {}).get("stock_items", []):
            _upsert_master_record(
                db,
                conn=conn,
                master_type="stock_item",
                name=str(s_item["name"]),
                parent_name="Primary",
                raw_data={"source": "finpilot_created", **s_item},
            )
        db.flush()
        tx_id_str = (job.request_payload or {}).get("transaction_id")
        if tx_id_str:
            from app.modules.accounting import automation_service

            automation_service.re_evaluate_trade_transaction_after_master_sync(
                db,
                organization_id=conn.organization_id,
                transaction_id=uuid.UUID(str(tx_id_str)),
                actor_user_id=job.created_by_user_id,
            )
        batch_id_str = (job.request_payload or {}).get("journal_batch_id")
        if batch_id_str:
            from app.modules.accounting import journal_service

            journal_service.re_evaluate_journal_batch_after_master_sync(
                db,
                organization_id=conn.organization_id,
                batch_id=uuid.UUID(str(batch_id_str)),
            )
        match_id_str = (job.request_payload or {}).get("reconciliation_match_id")
        if match_id_str:
            from app.modules.reconciliation.models import ReconciliationMatch

            linked_match = db.scalar(
                select(ReconciliationMatch).where(
                    ReconciliationMatch.id == uuid.UUID(str(match_id_str)),
                    ReconciliationMatch.organization_id == conn.organization_id,
                )
            )
            if linked_match is not None:
                expl = dict(linked_match.explanation or {})
                expl["ledger_creation_status"] = "ready"
                expl.pop("ledger_creation_error", None)
                linked_match.explanation = expl
    elif job.voucher_id:
        voucher = db.scalar(select(TallyVoucher).where(TallyVoucher.id == job.voucher_id))
        if voucher is not None:
            voucher.posting_status = TallyVoucherPostingStatus.POSTED
            voucher.tally_guid = parsed.get("guid") or voucher.tally_guid
            voucher.tally_master_id = parsed.get("last_vch_id") or voucher.tally_master_id
            voucher.posted_at = datetime.now(UTC)
            from app.modules.accounting.models import (
                JournalBatchStatus,
                JournalDraftVoucher,
                JournalImportBatch,
                TradeTransaction,
                TradeTransactionStatus,
            )

            linked_tx = db.scalar(
                select(TradeTransaction).where(TradeTransaction.tally_voucher_id == job.voucher_id)
            )
            if linked_tx is not None:
                linked_tx.status = TradeTransactionStatus.POSTED
                linked_tx.posting_result = {
                    "status": "posted",
                    "tally_guid": voucher.tally_guid,
                    "tally_master_id": voucher.tally_master_id,
                    "posted_at": voucher.posted_at.isoformat(),
                }
            j_draft = db.scalar(
                select(JournalDraftVoucher).where(
                    JournalDraftVoucher.tally_voucher_id == job.voucher_id
                )
            )
            if j_draft is not None:
                j_draft.status = JournalBatchStatus.POSTED
                j_draft.posting_result = {
                    "status": "posted",
                    "tally_guid": voucher.tally_guid,
                    "tally_master_id": voucher.tally_master_id,
                    "posted_at": voucher.posted_at.isoformat(),
                }
                batch_drafts = list(
                    db.scalars(
                        select(JournalDraftVoucher).where(
                            JournalDraftVoucher.batch_id == j_draft.batch_id
                        )
                    ).all()
                )
                j_batch = db.scalar(
                    select(JournalImportBatch).where(JournalImportBatch.id == j_draft.batch_id)
                )
                if j_batch is not None and all(
                    d.status == JournalBatchStatus.POSTED for d in batch_drafts
                ):
                    j_batch.status = JournalBatchStatus.POSTED
            from app.modules.reconciliation.models import (
                ReconciliationMatch,
                ReconciliationMatchStatus,
            )
            from app.modules.reconciliation.service import _linked_items_for_match

            recon_m = db.scalar(
                select(ReconciliationMatch).where(
                    ReconciliationMatch.tally_voucher_id == job.voucher_id
                )
            )
            if recon_m is not None:
                recon_m.status = ReconciliationMatchStatus.POSTED
                recon_m.posting_result = {
                    "status": "posted",
                    "tally_guid": voucher.tally_guid,
                    "tally_master_id": voucher.tally_master_id,
                    "posted_at": voucher.posted_at.isoformat(),
                }
                r_txns, r_entries = _linked_items_for_match(db, match=recon_m)
                for rt in r_txns:
                    rt.reconciliation_status = "settled"
                for re_entry in r_entries:
                    if not recon_m.is_partial_payment:
                        re_entry.reconciliation_status = "settled"
            from app.modules.work_orders.models import (
                WorkOrderBillingRecord,
                WorkOrderBillingStatus,
            )

            wo_bill = db.scalar(
                select(WorkOrderBillingRecord).where(
                    WorkOrderBillingRecord.tally_voucher_id == job.voucher_id
                )
            )
            if wo_bill is not None:
                wo_bill.status = WorkOrderBillingStatus.POSTED
                wo_bill.posting_result = {
                    "status": "posted",
                    "tally_guid": voucher.tally_guid,
                    "tally_master_id": voucher.tally_master_id,
                    "posted_at": voucher.posted_at.isoformat(),
                }
            from app.modules.payroll.models import PayrollRun, PayrollRunStatus

            p_run = db.scalar(
                select(PayrollRun).where(PayrollRun.tally_voucher_id == job.voucher_id)
            )
            if p_run is not None:
                p_run.status = PayrollRunStatus.POSTED
                p_run.posting_result = {
                    "status": "posted",
                    "tally_guid": voucher.tally_guid,
                    "tally_master_id": voucher.tally_master_id,
                    "posted_at": voucher.posted_at.isoformat(),
                }

    job.status = TallyJobStatus.SUCCEEDED
    job.result_payload = parsed
    write_integration_log(
        db,
        organization_id=conn.organization_id,
        connection_id=conn.id,
        job_id=job.id,
        event_type="job.succeeded",
        operation=job.operation.value,
        message=f"Completed Tally job {job.operation.value}.",
        duration_ms=payload.duration_ms,
        details={"attempts": job.attempts},
    )
    db.commit()
    db.refresh(job)
    return job
