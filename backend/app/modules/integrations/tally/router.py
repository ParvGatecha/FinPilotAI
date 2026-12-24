"""FastAPI routes for Tally Prime cloud management and outbound local agent sync."""

import uuid

from fastapi import APIRouter, Depends, Header, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.exceptions import NotFoundError
from app.core.security import Permission, TenantContext, require_permission
from app.modules.integrations.models import (
    TallyConnection,
    TallyIntegrationLog,
    TallyMasterRecord,
    TallySyncJob,
    TallyVoucher,
)
from app.modules.integrations.tally import service
from app.modules.integrations.tally.schemas import (
    AgentHeartbeatRequest,
    AgentJobResultRequest,
    TallyConnectionCreate,
    TallyConnectionCreatedResponse,
    TallyConnectionResponse,
    TallyIntegrationLogResponse,
    TallyMasterResponse,
    TallyReadJobRequest,
    TallySyncJobResponse,
    TallyVoucherApprovalDecision,
    TallyVoucherDraftCreate,
    TallyVoucherQueuePostRequest,
    TallyVoucherResponse,
)

router = APIRouter(prefix="/tally", tags=["tally-integration"])


def get_current_tally_agent(
    x_tally_connection_id: str | None = Header(default=None),
    x_tally_agent_token: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> TallyConnection:
    return service.authenticate_tally_agent(
        db,
        connection_id_header=x_tally_connection_id,
        agent_token_header=x_tally_agent_token,
    )


@router.post(
    "/connections",
    response_model=TallyConnectionCreatedResponse,
    status_code=status.HTTP_201_CREATED,
)
def register_tally_connection(
    payload: TallyConnectionCreate,
    ctx: TenantContext = Depends(require_permission(Permission.INTEGRATIONS_MANAGE)),
    db: Session = Depends(get_db),
) -> TallyConnectionCreatedResponse:
    return service.register_connection(db, ctx=ctx, payload=payload)


@router.get("/connections", response_model=list[TallyConnectionResponse])
def list_tally_connections(
    ctx: TenantContext = Depends(require_permission(Permission.INTEGRATIONS_MANAGE)),
    db: Session = Depends(get_db),
) -> list[TallyConnection]:
    return service.list_connections(db, ctx=ctx)


@router.get("/connections/{connection_id}", response_model=TallyConnectionResponse)
def get_tally_connection(
    connection_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.INTEGRATIONS_MANAGE)),
    db: Session = Depends(get_db),
) -> TallyConnection:
    return service.get_connection_for_org(
        db, organization_id=ctx.organization_id, connection_id=connection_id
    )


@router.delete("/connections/{connection_id}", response_model=TallyConnectionResponse)
def revoke_tally_connection(
    connection_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.INTEGRATIONS_MANAGE)),
    db: Session = Depends(get_db),
) -> TallyConnection:
    return service.revoke_connection(db, ctx=ctx, connection_id=connection_id)


@router.get("/connections/{connection_id}/masters", response_model=list[TallyMasterResponse])
def list_tally_masters(
    connection_id: uuid.UUID,
    master_type: str | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> list[TallyMasterRecord]:
    service.get_connection_for_org(
        db, organization_id=ctx.organization_id, connection_id=connection_id
    )
    stmt = select(TallyMasterRecord).where(
        TallyMasterRecord.organization_id == ctx.organization_id,
        TallyMasterRecord.connection_id == connection_id,
    )
    if master_type:
        stmt = stmt.where(TallyMasterRecord.master_type == master_type)
    return list(db.scalars(stmt.order_by(TallyMasterRecord.name.asc())).all())


@router.get("/connections/{connection_id}/logs", response_model=list[TallyIntegrationLogResponse])
def list_tally_logs(
    connection_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.INTEGRATIONS_MANAGE)),
    db: Session = Depends(get_db),
) -> list[TallyIntegrationLog]:
    service.get_connection_for_org(
        db, organization_id=ctx.organization_id, connection_id=connection_id
    )
    return list(
        db.scalars(
            select(TallyIntegrationLog)
            .where(
                TallyIntegrationLog.organization_id == ctx.organization_id,
                TallyIntegrationLog.connection_id == connection_id,
            )
            .order_by(TallyIntegrationLog.created_at.desc())
            .limit(200)
        ).all()
    )


@router.post(
    "/sync-jobs",
    response_model=TallySyncJobResponse,
    status_code=status.HTTP_201_CREATED,
)
def queue_tally_read_job(
    payload: TallyReadJobRequest,
    ctx: TenantContext = Depends(require_permission(Permission.INTEGRATIONS_MANAGE)),
    db: Session = Depends(get_db),
) -> TallySyncJob:
    return service.queue_read_job(db, ctx=ctx, payload=payload)


@router.get("/sync-jobs/{job_id}", response_model=TallySyncJobResponse)
def get_tally_sync_job(
    job_id: uuid.UUID,
    ctx: TenantContext = Depends(require_permission(Permission.INTEGRATIONS_MANAGE)),
    db: Session = Depends(get_db),
) -> TallySyncJob:
    job = db.scalar(
        select(TallySyncJob).where(
            TallySyncJob.id == job_id,
            TallySyncJob.organization_id == ctx.organization_id,
        )
    )
    if job is None:
        raise NotFoundError("Tally sync job not found in this organization.")
    return job


@router.get("/vouchers", response_model=list[TallyVoucherResponse])
def list_tally_vouchers(
    connection_id: uuid.UUID | None = None,
    direction: str | None = None,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_VIEW)),
    db: Session = Depends(get_db),
) -> list[TallyVoucher]:
    stmt = select(TallyVoucher).where(TallyVoucher.organization_id == ctx.organization_id)
    if connection_id:
        stmt = stmt.where(TallyVoucher.connection_id == connection_id)
    if direction:
        stmt = stmt.where(TallyVoucher.direction == direction)
    return list(db.scalars(stmt.order_by(TallyVoucher.created_at.desc())).all())


@router.post(
    "/vouchers",
    response_model=TallyVoucherResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_tally_voucher_draft(
    payload: TallyVoucherDraftCreate,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_CREATE)),
    db: Session = Depends(get_db),
) -> TallyVoucher:
    return service.create_draft_voucher(db, ctx=ctx, payload=payload)


@router.post("/vouchers/{voucher_id}/approval", response_model=TallyVoucherResponse)
def decide_tally_voucher_approval(
    voucher_id: uuid.UUID,
    payload: TallyVoucherApprovalDecision,
    ctx: TenantContext = Depends(require_permission(Permission.INVOICES_APPROVE)),
    db: Session = Depends(get_db),
) -> TallyVoucher:
    return service.decide_voucher_approval(db, ctx=ctx, voucher_id=voucher_id, decision=payload)


@router.post("/vouchers/{voucher_id}/queue-post", response_model=TallySyncJobResponse)
def queue_tally_voucher_post(
    voucher_id: uuid.UUID,
    payload: TallyVoucherQueuePostRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ctx: TenantContext = Depends(require_permission(Permission.VOUCHERS_POST)),
    db: Session = Depends(get_db),
) -> TallySyncJob:
    job, status_code = service.queue_approved_voucher_post(
        db,
        ctx=ctx,
        voucher_id=voucher_id,
        approval_request_id=payload.approval_request_id,
        idempotency_key=idempotency_key,
    )
    response.status_code = status_code
    return job


# --- Outbound Local Windows Agent Endpoints ---


@router.post("/agent/heartbeat", response_model=TallyConnectionResponse)
def agent_heartbeat(
    payload: AgentHeartbeatRequest,
    conn: TallyConnection = Depends(get_current_tally_agent),
    db: Session = Depends(get_db),
) -> TallyConnection:
    return service.record_agent_heartbeat(db, conn=conn, payload=payload)


@router.post("/agent/commands/next", response_model=TallySyncJobResponse | None)
def agent_claim_next_command(
    response: Response,
    conn: TallyConnection = Depends(get_current_tally_agent),
    db: Session = Depends(get_db),
) -> TallySyncJob | None:
    job = service.claim_next_agent_job(db, conn=conn)
    if job is None:
        response.status_code = status.HTTP_204_NO_CONTENT
        return None
    return job


@router.post("/agent/commands/{job_id}/result", response_model=TallySyncJobResponse)
def agent_submit_command_result(
    job_id: uuid.UUID,
    payload: AgentJobResultRequest,
    conn: TallyConnection = Depends(get_current_tally_agent),
    db: Session = Depends(get_db),
) -> TallySyncJob:
    return service.submit_agent_job_result(db, conn=conn, job_id=job_id, payload=payload)
