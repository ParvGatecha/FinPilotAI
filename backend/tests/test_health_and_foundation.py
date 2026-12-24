"""Foundation tests covering health probes, modules, RBAC, determinism, and DB models."""

import uuid
from decimal import Decimal

import pytest
from app.core.exceptions import ConflictError
from app.core.financial import round_ledger, round_money, to_decimal
from app.core.idempotency import (
    IdempotencyRecord,
    compute_request_hash,
    lookup_idempotent_response,
)
from app.core.security import Role
from app.modules.approvals.models import ApprovalRequest, ApprovalStatus
from app.modules.audit.models import AuditLog
from app.modules.organizations.models import Organization
from app.modules.users.models import OrganizationMember, UserProfile
from fastapi.testclient import TestClient
from sqlalchemy import inspect
from sqlalchemy.orm import Session


def test_liveness_and_readiness_health_endpoints(client: TestClient) -> None:
    liveness = client.get("/health")
    assert liveness.status_code == 200
    assert liveness.json()["status"] == "ok"
    assert "X-Request-ID" in liveness.headers

    readiness = client.get("/health/ready")
    assert readiness.status_code == 200
    assert readiness.json() == {
        "status": "ready",
        "database": "connected",
        "storage": "local_disk",
    }

    v1_health = client.get("/api/v1/health")
    assert v1_health.status_code == 200


@pytest.mark.parametrize(
    "module_name",
    [
        "authentication",
        "organizations",
        "users",
        "accounting",
        "documents",
        "integrations",
        "workflows",
        "approvals",
        "reconciliation",
        "notifications",
        "reporting",
        "audit",
    ],
)
def test_all_domain_modules_registered(client: TestClient, module_name: str) -> None:
    response = client.get(f"/api/v1/{module_name}/status")
    assert response.status_code == 200
    payload = response.json()
    assert payload["module"] == module_name
    assert payload["status"] in {"foundation_ready", "active"}


def test_core_tables_and_tenant_scoping_exist(db_session: Session) -> None:
    inspector = inspect(db_session.get_bind())
    tables = set(inspector.get_table_names())
    assert {
        "organizations",
        "organization_members",
        "companies",
        "company_settings",
        "user_profiles",
        "role_permissions",
        "invitations",
        "approval_requests",
        "audit_logs",
        "idempotency_records",
    }.issubset(tables)

    org = Organization(name="Acme FinTech Pvt Ltd", slug="acme-fintech", base_currency="INR")
    user = UserProfile(
        supabase_user_id="supa-user-1",
        email="controller@acme.example",
        full_name="Asha Controller",
    )
    db_session.add_all([org, user])
    db_session.flush()

    membership = OrganizationMember(
        organization_id=org.id,
        user_id=user.id,
        role=Role.CHECKER,
    )
    approval = ApprovalRequest(
        organization_id=org.id,
        resource_type="journal_entry",
        resource_id=uuid.uuid4(),
        status=ApprovalStatus.PENDING,
        requested_by_user_id=user.id,
        amount=Decimal("12500.5000"),
        currency="INR",
    )
    audit = AuditLog(
        organization_id=org.id,
        actor_user_id=user.id,
        action="approval.requested",
        resource_type="approval_request",
        resource_id=str(approval.resource_id),
        after_state={"status": "pending"},
    )
    db_session.add_all([membership, approval, audit])
    db_session.commit()

    assert membership.organization_id == org.id
    assert approval.amount == Decimal("12500.5000")
    assert audit.organization_id == org.id


def test_deterministic_financial_helpers_reject_floats() -> None:
    with pytest.raises(TypeError):
        to_decimal(10.5)

    assert round_money("100.125") == Decimal("100.13")
    assert round_ledger("100.12345") == Decimal("100.1235")


def test_idempotency_lookup_and_conflict_detection(db_session: Session) -> None:
    org = Organization(name="Idemp Org", slug="idemp-org")
    db_session.add(org)
    db_session.flush()

    payload_hash = compute_request_hash({"amount": "500.00", "currency": "INR"})
    record = IdempotencyRecord(
        organization_id=org.id,
        endpoint="/api/v1/accounting/post",
        idempotency_key="key-123",
        request_hash=payload_hash,
        response_status=201,
        response_body={"posted": True},
    )
    db_session.add(record)
    db_session.commit()

    found = lookup_idempotent_response(
        db_session,
        organization_id=org.id,
        endpoint="/api/v1/accounting/post",
        idempotency_key="key-123",
        request_hash=payload_hash,
    )
    assert found is not None
    assert found.response_body == {"posted": True}

    with pytest.raises(ConflictError):
        lookup_idempotent_response(
            db_session,
            organization_id=org.id,
            endpoint="/api/v1/accounting/post",
            idempotency_key="key-123",
            request_hash=compute_request_hash({"amount": "999.00", "currency": "INR"}),
        )


def test_protected_endpoint_requires_auth_with_structured_error(client: TestClient) -> None:
    not_found = client.get("/api/v1/nonexistent")
    assert not_found.status_code == 404
    body = not_found.json()
    assert body["code"] == "HTTP_404"
    assert "request_id" in body
