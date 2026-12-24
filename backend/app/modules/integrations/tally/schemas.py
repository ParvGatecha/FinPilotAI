"""Pydantic schemas for Tally Prime integration, validation, sync jobs, and agent protocol."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.financial import to_decimal
from app.modules.integrations.models import (
    TallyCommandType,
    TallyConnectionStatus,
    TallyJobStatus,
    TallyVoucherPostingStatus,
    TallyVoucherType,
)


class TallyConnectionCreate(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    company_id: uuid.UUID | None = None
    tally_company_name: str | None = Field(default=None, max_length=250)


class TallyConnectionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    company_id: uuid.UUID | None
    name: str
    tally_company_name: str | None
    tally_company_guid: str | None
    tally_version: str | None
    agent_hostname: str | None
    token_prefix: str
    status: TallyConnectionStatus
    last_heartbeat_at: datetime | None
    last_error: str | None
    is_active: bool
    created_at: datetime


class TallyConnectionCreatedResponse(BaseModel):
    connection: TallyConnectionResponse
    agent_token: str


class TallyMasterResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    connection_id: uuid.UUID
    master_type: str
    name: str
    parent_name: str | None
    guid: str | None
    gstin: str | None
    is_revenue: bool | None
    opening_balance: Decimal
    synced_at: datetime


class TallyVoucherEntryInput(BaseModel):
    ledger_name: str = Field(min_length=1, max_length=255)
    amount: Decimal
    is_debit: bool
    gst_rate: Decimal | None = None
    hsn_sac: str | None = Field(default=None, max_length=16)

    @field_validator("amount", "gst_rate", mode="before")
    @classmethod
    def reject_float_amounts(cls, value: Any) -> Any:
        if value is None:
            return None
        return to_decimal(value)


class TallyVoucherDraftCreate(BaseModel):
    connection_id: uuid.UUID
    company_id: uuid.UUID | None = None
    voucher_type: TallyVoucherType
    external_reference: str = Field(min_length=1, max_length=128)
    voucher_date: date
    party_ledger_name: str | None = Field(default=None, max_length=255)
    narration: str | None = Field(default=None, max_length=1000)
    total_amount: Decimal
    gst_applicable: bool = False
    party_gstin: str | None = Field(default=None, max_length=15)
    place_of_supply: str | None = Field(default=None, max_length=64)
    cgst_amount: Decimal = Decimal("0.00")
    sgst_amount: Decimal = Decimal("0.00")
    igst_amount: Decimal = Decimal("0.00")
    entries: list[TallyVoucherEntryInput] = Field(min_length=2)
    request_approval: bool = True

    @field_validator("total_amount", "cgst_amount", "sgst_amount", "igst_amount", mode="before")
    @classmethod
    def reject_float_totals(cls, value: Any) -> Decimal:
        return to_decimal(value)


class TallyVoucherQueuePostRequest(BaseModel):
    approval_request_id: uuid.UUID


class TallyVoucherApprovalDecision(BaseModel):
    approve: bool
    notes: str | None = Field(default=None, max_length=500)


class TallyVoucherResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    connection_id: uuid.UUID
    company_id: uuid.UUID | None
    direction: str
    voucher_type: TallyVoucherType
    voucher_number: str | None
    external_reference: str
    voucher_date: date
    party_ledger_name: str | None
    narration: str | None
    total_amount: Decimal
    gst_applicable: bool
    party_gstin: str | None
    place_of_supply: str | None
    cgst_amount: Decimal
    sgst_amount: Decimal
    igst_amount: Decimal
    entries: list[dict[str, Any]]
    approval_request_id: uuid.UUID | None
    posting_status: TallyVoucherPostingStatus
    tally_guid: str | None
    tally_master_id: str | None
    idempotency_key: str | None
    posted_at: datetime | None
    created_at: datetime


class TallyReadJobRequest(BaseModel):
    connection_id: uuid.UUID
    operation: TallyCommandType
    from_date: date | None = None
    to_date: date | None = None


class TallySyncJobResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    connection_id: uuid.UUID
    operation: TallyCommandType
    direction: str
    status: TallyJobStatus
    idempotency_key: str | None
    external_reference: str | None
    approval_request_id: uuid.UUID | None
    voucher_id: uuid.UUID | None
    xml_payload: str
    result_payload: dict[str, Any] | None
    attempts: int
    max_attempts: int
    error_message: str | None
    dispatched_at: datetime | None
    completed_at: datetime | None
    created_at: datetime


class TallyIntegrationLogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    connection_id: uuid.UUID
    job_id: uuid.UUID | None
    level: str
    event_type: str
    operation: str | None
    message: str
    duration_ms: int | None
    details: dict[str, Any] | None
    created_at: datetime


class AgentHeartbeatRequest(BaseModel):
    tally_reachable: bool
    agent_hostname: str | None = Field(default=None, max_length=200)
    tally_company_name: str | None = Field(default=None, max_length=250)
    tally_company_guid: str | None = Field(default=None, max_length=128)
    tally_version: str | None = Field(default=None, max_length=64)
    error_message: str | None = Field(default=None, max_length=1000)


class AgentJobResultRequest(BaseModel):
    success: bool
    raw_xml_response: str | None = None
    parsed_result: dict[str, Any] | None = None
    error_message: str | None = None
    attempts_used: int = Field(default=1, ge=1, le=20)
    duration_ms: int | None = Field(default=None, ge=0)
