"""Pydantic schemas for workflow definitions, approval actions, history, and task execution."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.financial import to_decimal
from app.modules.workflows.models import WorkflowStatus, WorkflowTaskStatus


class TaskTemplateItem(BaseModel):
    task_key: str = Field(min_length=1, max_length=80)
    task_name: str = Field(min_length=1, max_length=200)
    task_type: Literal[
        "validate_policy",
        "tally_post",
        "update_ledger",
        "notify_stakeholders",
        "custom_step",
    ]
    sequence_order: int = Field(ge=1)
    condition_expr: dict[str, Any] | None = None
    max_retries: int = Field(default=2, ge=0, le=10)
    timeout_seconds: int = Field(default=30, ge=1, le=3600)


class WorkflowDefinitionCreate(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    code: str = Field(min_length=2, max_length=64)
    resource_type: str = Field(min_length=2, max_length=80)
    require_reviewer: bool = True
    require_checker: bool = True
    allow_self_approval: bool = False
    amount_threshold_for_checker: Decimal = Decimal("0.00")
    tasks_template: list[TaskTemplateItem] = Field(default_factory=list)

    @field_validator("amount_threshold_for_checker", mode="before")
    @classmethod
    def coerce_threshold(cls, value: Any) -> Decimal:
        return to_decimal(value)


class WorkflowDefinitionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    code: str
    resource_type: str
    require_reviewer: bool
    require_checker: bool
    allow_self_approval: bool
    amount_threshold_for_checker: Decimal
    tasks_template: list[dict[str, Any]]
    is_active: bool
    created_at: datetime


class WorkflowInstanceCreate(BaseModel):
    definition_id: uuid.UUID
    company_id: uuid.UUID | None = None
    resource_type: str = Field(min_length=2, max_length=80)
    resource_id: uuid.UUID | None = None
    title: str = Field(min_length=2, max_length=255)
    amount: Decimal
    currency: str = Field(default="INR", min_length=3, max_length=3)
    assigned_reviewer_id: uuid.UUID | None = None
    assigned_checker_id: uuid.UUID | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    scheduled_at: datetime | None = None
    submit_immediately: bool = False

    @field_validator("amount", mode="before")
    @classmethod
    def coerce_amount(cls, value: Any) -> Decimal:
        return to_decimal(value)


class WorkflowSubmitRequest(BaseModel):
    comment: str | None = Field(default=None, max_length=500)
    assigned_reviewer_id: uuid.UUID | None = None
    assigned_checker_id: uuid.UUID | None = None
    payload: dict[str, Any] | None = None


class WorkflowDecisionRequest(BaseModel):
    comment: str | None = Field(default=None, max_length=500)


class WorkflowRejectRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)
    comment: str | None = Field(default=None, max_length=500)


class WorkflowExecuteRequest(BaseModel):
    force_run: bool = False


class ApprovalHistoryEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    workflow_instance_id: uuid.UUID
    stage_name: str
    action: str
    from_status: str | None
    to_status: str
    actor_user_id: uuid.UUID | None
    actor_role: str | None
    comment: str | None
    reason: str | None
    metadata_json: dict[str, Any] | None
    created_at: datetime


class WorkflowTaskExecutionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workflow_instance_id: uuid.UUID
    task_key: str
    task_name: str
    task_type: str
    sequence_order: int
    condition_expr: dict[str, Any] | None
    status: WorkflowTaskStatus
    attempts: int
    max_retries: int
    timeout_seconds: int
    input_payload: dict[str, Any]
    output_payload: dict[str, Any] | None
    error_message: str | None
    started_at: datetime | None
    completed_at: datetime | None


class WorkflowInstanceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    definition_id: uuid.UUID
    company_id: uuid.UUID | None
    resource_type: str
    resource_id: uuid.UUID
    title: str
    amount: Decimal
    currency: str
    status: WorkflowStatus
    required_stages: list[str]
    completed_stages: list[str]
    submitted_by_user_id: uuid.UUID
    assigned_reviewer_id: uuid.UUID | None
    assigned_checker_id: uuid.UUID | None
    approval_request_id: uuid.UUID | None
    submission_count: int
    rejection_reason: str | None
    payload: dict[str, Any]
    idempotency_key: str | None
    scheduled_at: datetime | None
    execution_started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime
    history: list[ApprovalHistoryEventResponse] = Field(default_factory=list)
    tasks: list[WorkflowTaskExecutionResponse] = Field(default_factory=list)
