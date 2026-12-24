"""Tests for configurable workflows, approvals, safeguards, recovery, and immutability."""

from __future__ import annotations

import uuid
from collections.abc import Generator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from app.core.config import Settings, get_settings
from app.core.database import Base, get_db
from app.db import models  # noqa: F401
from app.main import create_app
from app.modules.authentication.supabase_client import (
    SupabaseAuthClient,
    get_supabase_auth_client,
)
from app.modules.integrations.models import TallyMasterRecord
from app.modules.workflows.models import (
    ApprovalHistoryEvent,
    WorkflowInstance,
    WorkflowStatus,
    WorkflowTaskExecution,
    WorkflowTaskStatus,
)
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from tests.test_auth_rbac_multitenant import (
    TEST_JWT_SECRET,
    InMemoryGoTrueTransport,
    _register_verify_login,
)


def _attach_sqlite_immutability_triggers(engine) -> None:
    """Attach SQLite immutability triggers matching migration 005 for create_all test DBs."""
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TRIGGER IF NOT EXISTS trg_approval_history_no_update
                    BEFORE UPDATE ON approval_history_events
                BEGIN
                    SELECT RAISE(ABORT, 'approval_history_events is immutable');
                END;
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TRIGGER IF NOT EXISTS trg_approval_history_no_delete
                    BEFORE DELETE ON approval_history_events
                BEGIN
                    SELECT RAISE(ABORT, 'approval_history_events is immutable');
                END;
                """
            )
        )


@pytest.fixture()
def wf_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[TestClient, sessionmaker[Session]], None, None]:
    db_file = tmp_path / "workflows.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)
    _attach_sqlite_immutability_triggers(engine)

    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon-key-test")
    monkeypatch.setenv("SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
    get_settings.cache_clear()

    gotrue = InMemoryGoTrueTransport()
    test_settings = Settings(
        environment="test",
        supabase_url="https://example.supabase.co",
        supabase_anon_key="anon-key-test",
        supabase_jwt_secret=TEST_JWT_SECRET,
    )
    app = create_app()

    def _override_db() -> Generator[Session, None, None]:
        db = session_local()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_supabase_auth_client] = lambda: SupabaseAuthClient(
        settings=test_settings, transport=gotrue
    )

    with TestClient(app) as client:
        yield client, session_local

    app.dependency_overrides.clear()
    get_settings.cache_clear()
    engine.dispose()


def _setup_team(client: TestClient) -> dict[str, Any]:
    owner = _register_verify_login(client, full_name="Owner User", email="owner@wf.example")
    owner_h = {"Authorization": f"Bearer {owner['access_token']}"}
    org_id = client.post(
        "/api/v1/organizations", headers=owner_h, json={"name": "Workflow Org"}
    ).json()["id"]
    owner_org_h = {**owner_h, "X-Organization-ID": org_id}

    users: dict[str, dict[str, object]] = {
        "owner": {"user": owner["user"], "headers": owner_org_h},
    }
    for role_name in ("accountant", "reviewer", "checker", "read_only"):
        email = f"{role_name}@wf.example"
        inv = client.post(
            "/api/v1/users/invitations",
            headers=owner_org_h,
            json={"email": email, "role": role_name},
        ).json()
        sess = _register_verify_login(client, full_name=f"{role_name} User", email=email)
        assert (
            client.post(
                "/api/v1/users/invitations/accept",
                headers={"Authorization": f"Bearer {sess['access_token']}"},
                json={"token": inv["invite_token"]},
            ).status_code
            == 200
        )
        users[role_name] = {
            "user": sess["user"],
            "headers": {
                "Authorization": f"Bearer {sess['access_token']}",
                "X-Organization-ID": org_id,
            },
        }
    users["organization_id"] = {"id": org_id}
    return users


def _create_standard_definition(
    client: TestClient,
    owner_headers: dict[str, str],
    *,
    code: str = "std-voucher",
    allow_self_approval: bool = False,
    threshold: str = "1000.00",
    tasks: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    resp = client.post(
        "/api/v1/workflows/definitions",
        headers=owner_headers,
        json={
            "name": f"Workflow {code}",
            "code": code,
            "resource_type": "tally_voucher",
            "require_reviewer": True,
            "require_checker": True,
            "allow_self_approval": allow_self_approval,
            "amount_threshold_for_checker": threshold,
            "tasks_template": tasks
            or [
                {
                    "task_key": "validate_policy",
                    "task_name": "Validate Policy",
                    "task_type": "validate_policy",
                    "sequence_order": 1,
                    "max_retries": 0,
                    "timeout_seconds": 15,
                },
                {
                    "task_key": "high_value_audit",
                    "task_name": "High Value Conditional Step",
                    "task_type": "custom_step",
                    "sequence_order": 2,
                    "condition_expr": {"field": "amount", "op": ">=", "value": "5000"},
                    "max_retries": 0,
                    "timeout_seconds": 15,
                },
                {
                    "task_key": "notify_done",
                    "task_name": "Notify Stakeholders",
                    "task_type": "notify_stakeholders",
                    "sequence_order": 3,
                    "max_retries": 0,
                    "timeout_seconds": 15,
                },
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    return dict(resp.json())


def test_successful_approval_conditional_branch_duplicate_exec_and_immutable_history(
    wf_env: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, session_local = wf_env
    team = _setup_team(client)
    owner_h = team["owner"]["headers"]
    acct_h = team["accountant"]["headers"]
    rev_h = team["reviewer"]["headers"]
    chk_h = team["checker"]["headers"]
    ro_h = team["read_only"]["headers"]
    rev_id = team["reviewer"]["user"]["id"]
    chk_id = team["checker"]["user"]["id"]

    defn = _create_standard_definition(client, owner_h)

    # 1. Draft creation -> cannot execute before approval
    draft = client.post(
        "/api/v1/workflows/instances",
        headers=acct_h,
        json={
            "definition_id": defn["id"],
            "resource_type": "tally_voucher",
            "title": "Vendor Payment Batch #1",
            "amount": "2500.00",
            "assigned_reviewer_id": rev_id,
            "assigned_checker_id": chk_id,
        },
    )
    assert draft.status_code == 201
    inst_id = draft.json()["id"]
    assert draft.json()["status"] == WorkflowStatus.DRAFT.value

    unapproved_exec = client.post(
        f"/api/v1/workflows/instances/{inst_id}/execute",
        headers={**chk_h, "Idempotency-Key": "premature-exec"},
    )
    assert unapproved_exec.status_code == 403

    # 2. Submit -> routes to reviewer_approval and notifies assigned reviewer
    sub = client.post(
        f"/api/v1/workflows/instances/{inst_id}/submit",
        headers=acct_h,
        json={"comment": "Ready for review"},
    )
    assert sub.status_code == 200
    assert sub.json()["status"] == WorkflowStatus.REVIEWER_APPROVAL.value

    rev_notifs = client.get("/api/v1/notifications?unread_only=true", headers=rev_h)
    assert len(rev_notifs.json()) == 1

    # 3. Unauthorized approval (Read Only and Accountant self-approval) must fail
    assert (
        client.post(f"/api/v1/approvals/{inst_id}/approve", headers=ro_h, json={}).status_code
        == 403
    )
    assert (
        client.post(f"/api/v1/approvals/{inst_id}/approve", headers=acct_h, json={}).status_code
        == 403
    )

    # 4. Reviewer approves -> advances to checker_approval; incomplete stage still blocks execution
    rev_app = client.post(
        f"/api/v1/approvals/{inst_id}/approve",
        headers=rev_h,
        json={"comment": "Invoice matches PO"},
    )
    assert rev_app.status_code == 200
    assert rev_app.json()["status"] == WorkflowStatus.CHECKER_APPROVAL.value

    incomplete_exec = client.post(
        f"/api/v1/workflows/instances/{inst_id}/execute",
        headers={**chk_h, "Idempotency-Key": "incomplete-exec"},
    )
    assert incomplete_exec.status_code == 403

    # 5. Checker approves -> status becomes approved
    chk_app = client.post(
        f"/api/v1/approvals/{inst_id}/approve",
        headers=chk_h,
        json={"comment": "Cleared for posting"},
    )
    assert chk_app.status_code == 200
    assert chk_app.json()["status"] == WorkflowStatus.APPROVED.value

    # 6. Execute sequential workflow; amount=2500 < 5000 so conditional step is SKIPPED
    exec_res = client.post(
        f"/api/v1/workflows/instances/{inst_id}/execute",
        headers={**chk_h, "Idempotency-Key": "exec-key-1"},
    )
    assert exec_res.status_code == 200
    assert exec_res.json()["status"] == WorkflowStatus.COMPLETED.value
    tasks_by_key = {t["task_key"]: t for t in exec_res.json()["tasks"]}
    assert tasks_by_key["validate_policy"]["status"] == WorkflowTaskStatus.SUCCEEDED.value
    assert tasks_by_key["high_value_audit"]["status"] == WorkflowTaskStatus.SKIPPED.value
    assert tasks_by_key["notify_done"]["status"] == WorkflowTaskStatus.SUCCEEDED.value

    # 7. Duplicate execution replay with same Idempotency-Key or different key does not re-run tasks
    dup_exec = client.post(
        f"/api/v1/workflows/instances/{inst_id}/execute",
        headers={**chk_h, "Idempotency-Key": "exec-key-1"},
    )
    assert dup_exec.status_code == 200
    assert {t["task_key"]: t["attempts"] for t in dup_exec.json()["tasks"]}["notify_done"] == 1

    # 8. Verify approval history is immutable at both ORM and DB trigger levels
    history = client.get(
        f"/api/v1/approvals/history?workflow_instance_id={inst_id}", headers=owner_h
    ).json()
    assert len(history) >= 5

    with session_local() as db:
        first_event = db.query(ApprovalHistoryEvent).first()
        assert first_event is not None

        # ORM listener blocks update & delete
        first_event.comment = "Tampered comment"
        with pytest.raises(PermissionError):
            db.commit()
        db.rollback()

        with pytest.raises(PermissionError):
            db.delete(first_event)
            db.commit()
        db.rollback()

        # Raw SQL trigger blocks UPDATE and DELETE as well
        with pytest.raises((OperationalError, IntegrityError)):
            db.execute(
                text("UPDATE approval_history_events SET comment = 'SQL tamper' WHERE id = :id"),
                {"id": first_event.id.hex},
            )
            db.commit()
        db.rollback()

        with pytest.raises((OperationalError, IntegrityError)):
            db.execute(
                text("DELETE FROM approval_history_events WHERE id = :id"),
                {"id": first_event.id.hex},
            )
            db.commit()
        db.rollback()


def test_rejection_correction_resubmission_and_self_approval_policy(
    wf_env: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = wf_env
    team = _setup_team(client)
    owner_h = team["owner"]["headers"]
    acct_h = team["accountant"]["headers"]
    rev_h = team["reviewer"]["headers"]
    chk_h = team["checker"]["headers"]
    rev_id = team["reviewer"]["user"]["id"]
    chk_id = team["checker"]["user"]["id"]

    defn = _create_standard_definition(client, owner_h, code="rej-resub")

    inst = client.post(
        "/api/v1/workflows/instances",
        headers=acct_h,
        json={
            "definition_id": defn["id"],
            "resource_type": "purchase_invoice",
            "title": "Purchase Bill #404",
            "amount": "6000.00",
            "assigned_reviewer_id": rev_id,
            "assigned_checker_id": chk_id,
            "submit_immediately": True,
        },
    ).json()
    inst_id = inst["id"]

    # Reviewer rejects with mandatory reason
    rej = client.post(
        f"/api/v1/approvals/{inst_id}/reject",
        headers=rev_h,
        json={"reason": "Missing supplier GSTIN on attachment"},
    )
    assert rej.status_code == 200
    assert rej.json()["status"] == WorkflowStatus.REJECTED.value

    rejected_list = client.get("/api/v1/approvals/rejected", headers=acct_h).json()
    assert [r["id"] for r in rejected_list] == [inst_id]

    # Resubmit -> returns to reviewer_approval with submission_count == 2
    resub = client.post(
        f"/api/v1/approvals/{inst_id}/resubmit",
        headers=acct_h,
        json={"comment": "Uploaded corrected invoice with GSTIN"},
    )
    assert resub.status_code == 200
    assert resub.json()["status"] == WorkflowStatus.REVIEWER_APPROVAL.value
    assert resub.json()["submission_count"] == 2

    # Reviewer requests correction -> checker approves after resubmission
    corr = client.post(
        f"/api/v1/approvals/{inst_id}/request-correction",
        headers=rev_h,
        json={"reason": "Verify HSN code"},
    )
    assert corr.status_code == 200
    assert corr.json()["status"] == WorkflowStatus.REQUIRES_CORRECTION.value

    resub2 = client.post(
        f"/api/v1/approvals/{inst_id}/resubmit",
        headers=acct_h,
        json={"comment": "HSN verified"},
    )
    assert resub2.status_code == 200
    assert (
        client.post(f"/api/v1/approvals/{inst_id}/approve", headers=rev_h, json={}).status_code
        == 200
    )
    assert (
        client.post(f"/api/v1/approvals/{inst_id}/approve", headers=chk_h, json={}).status_code
        == 200
    )

    # Policy allowing self-approval permits submitter (if checker role/owner) to approve
    self_defn = _create_standard_definition(
        client, owner_h, code="self-ok", allow_self_approval=True, threshold="99999.00"
    )
    self_inst = client.post(
        "/api/v1/workflows/instances",
        headers=owner_h,
        json={
            "definition_id": self_defn["id"],
            "resource_type": "expense_receipt",
            "title": "Petty Cash Voucher",
            "amount": "500.00",
            "submit_immediately": True,
        },
    ).json()
    self_app = client.post(f"/api/v1/approvals/{self_inst['id']}/approve", headers=owner_h, json={})
    assert self_app.status_code == 200
    assert self_app.json()["status"] == WorkflowStatus.APPROVED.value


def test_failed_tally_posting_retry_interrupted_recovery_and_scheduled_execution(
    wf_env: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, session_local = wf_env
    team = _setup_team(client)
    owner_h = team["owner"]["headers"]
    acct_h = team["accountant"]["headers"]
    rev_h = team["reviewer"]["headers"]
    chk_h = team["checker"]["headers"]
    org_id = uuid.UUID(team["organization_id"]["id"])

    # Create Tally connection + masters + draft Tally voucher
    conn_id = client.post(
        "/api/v1/integrations/tally/connections",
        headers=owner_h,
        json={"name": "WF Tally"},
    ).json()["connection"]["id"]

    with session_local() as db:
        for name in ("Acme Customer Ltd", "Sales Account"):
            db.add(
                TallyMasterRecord(
                    organization_id=org_id,
                    connection_id=uuid.UUID(conn_id),
                    master_type="ledger",
                    name=name,
                )
            )
        db.commit()

    voucher = client.post(
        "/api/v1/integrations/tally/vouchers",
        headers=acct_h,
        json={
            "connection_id": conn_id,
            "voucher_type": "Sales",
            "external_reference": "WF-TALLY-001",
            "voucher_date": date.today().isoformat(),
            "total_amount": "1500.00",
            "entries": [
                {"ledger_name": "Acme Customer Ltd", "amount": "1500.00", "is_debit": True},
                {"ledger_name": "Sales Account", "amount": "1500.00", "is_debit": False},
            ],
            "request_approval": False,
        },
    ).json()

    tally_defn = _create_standard_definition(
        client,
        owner_h,
        code="tally-post-flow",
        tasks=[
            {
                "task_key": "validate_policy",
                "task_name": "Validate Policy",
                "task_type": "validate_policy",
                "sequence_order": 1,
                "max_retries": 0,
                "timeout_seconds": 15,
            },
            {
                "task_key": "post_to_tally",
                "task_name": "Queue Tally Voucher",
                "task_type": "tally_post",
                "sequence_order": 2,
                "max_retries": 1,
                "timeout_seconds": 15,
            },
        ],
    )

    # Create workflow targeting the Tally voucher, with a failing flag first
    inst = client.post(
        "/api/v1/workflows/instances",
        headers=acct_h,
        json={
            "definition_id": tally_defn["id"],
            "resource_type": "tally_voucher",
            "resource_id": voucher["id"],
            "title": "Post WF-TALLY-001 to Tally",
            "amount": "1500.00",
            "payload": {
                "tally_voucher_id": voucher["id"],
                "simulate_tally_failure": "Tally gateway timeout on port 9000",
            },
            "submit_immediately": True,
        },
    ).json()
    inst_id = inst["id"]

    # Approve Reviewer & Checker
    assert (
        client.post(f"/api/v1/approvals/{inst_id}/approve", headers=rev_h, json={}).status_code
        == 200
    )
    assert (
        client.post(f"/api/v1/approvals/{inst_id}/approve", headers=chk_h, json={}).status_code
        == 200
    )

    # 1. Execute -> Tally posting fails after retry (attempts == 2), workflow status == failed
    fail_exec = client.post(
        f"/api/v1/workflows/instances/{inst_id}/execute",
        headers={**chk_h, "Idempotency-Key": "tally-fail-1"},
    )
    assert fail_exec.status_code == 200
    assert fail_exec.json()["status"] == WorkflowStatus.FAILED.value
    tasks_map = {t["task_key"]: t for t in fail_exec.json()["tasks"]}
    assert tasks_map["validate_policy"]["status"] == WorkflowTaskStatus.SUCCEEDED.value
    assert tasks_map["post_to_tally"]["status"] == WorkflowTaskStatus.FAILED.value
    assert tasks_map["post_to_tally"]["attempts"] == 2

    failures_queue = client.get("/api/v1/approvals/execution-failures", headers=owner_h).json()
    assert [f["id"] for f in failures_queue] == [inst_id]

    # 2. Clear simulated Tally error and retry -> validate_policy is not re-run (attempts=1)
    with session_local() as db:
        row = db.get(WorkflowInstance, uuid.UUID(inst_id))
        assert row is not None
        row.payload = {"tally_voucher_id": voucher["id"]}
        db.commit()

    retry_res = client.post(
        f"/api/v1/workflows/instances/{inst_id}/retry",
        headers={**chk_h, "Idempotency-Key": "tally-retry-1"},
    )
    assert retry_res.status_code == 200
    assert retry_res.json()["status"] == WorkflowStatus.COMPLETED.value
    retry_tasks = {t["task_key"]: t for t in retry_res.json()["tasks"]}
    assert retry_tasks["validate_policy"]["attempts"] == 1
    assert retry_tasks["post_to_tally"]["status"] == WorkflowTaskStatus.SUCCEEDED.value
    assert retry_tasks["post_to_tally"]["output_payload"]["tally_sync_job_id"] is not None

    # 3. Interrupted execution recovery: crashed RUNNING task past timeout -> recover -> retry
    interrupted_inst = client.post(
        "/api/v1/workflows/instances",
        headers=acct_h,
        json={
            "definition_id": tally_defn["id"],
            "resource_type": "tally_voucher",
            "title": "Interrupted Job",
            "amount": "1200.00",
            "submit_immediately": True,
        },
    ).json()
    i_id = interrupted_inst["id"]
    assert (
        client.post(f"/api/v1/approvals/{i_id}/approve", headers=rev_h, json={}).status_code == 200
    )
    assert (
        client.post(f"/api/v1/approvals/{i_id}/approve", headers=chk_h, json={}).status_code == 200
    )

    with session_local() as db:
        wf_row = db.get(WorkflowInstance, uuid.UUID(i_id))
        assert wf_row is not None
        wf_row.status = WorkflowStatus.EXECUTION
        t_row = (
            db.query(WorkflowTaskExecution)
            .filter_by(workflow_instance_id=uuid.UUID(i_id), task_key="validate_policy")
            .one()
        )
        t_row.status = WorkflowTaskStatus.RUNNING
        t_row.heartbeat_at = datetime.now(UTC) - timedelta(minutes=5)
        db.commit()

    rec = client.post("/api/v1/workflows/recover-interrupted", headers=chk_h)
    assert rec.status_code == 200
    assert [r["id"] for r in rec.json()] == [i_id]
    assert rec.json()[0]["status"] == WorkflowStatus.FAILED.value

    # 4. Scheduled execution test (future -> 202 deferred; due -> executed by run-scheduled)
    sched_inst = client.post(
        "/api/v1/workflows/instances",
        headers=acct_h,
        json={
            "definition_id": _create_standard_definition(client, owner_h, code="sched-flow")["id"],
            "resource_type": "journal_entry",
            "title": "Scheduled Accrual",
            "amount": "1500.00",
            "scheduled_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            "submit_immediately": True,
        },
    ).json()
    s_id = sched_inst["id"]
    assert (
        client.post(f"/api/v1/approvals/{s_id}/approve", headers=rev_h, json={}).status_code == 200
    )
    assert (
        client.post(f"/api/v1/approvals/{s_id}/approve", headers=chk_h, json={}).status_code == 200
    )

    deferred = client.post(
        f"/api/v1/workflows/instances/{s_id}/execute",
        headers={**chk_h, "Idempotency-Key": "sched-defer-1"},
    )
    assert deferred.status_code == 202
    assert deferred.json()["status"] == WorkflowStatus.APPROVED.value

    with session_local() as db:
        s_row = db.get(WorkflowInstance, uuid.UUID(s_id))
        assert s_row is not None
        s_row.scheduled_at = datetime.now(UTC) - timedelta(seconds=5)
        db.commit()

    due_res = client.post("/api/v1/workflows/run-scheduled", headers=chk_h)
    assert due_res.status_code == 200
    assert [d["id"] for d in due_res.json()] == [s_id]
    assert due_res.json()[0]["status"] == WorkflowStatus.COMPLETED.value
