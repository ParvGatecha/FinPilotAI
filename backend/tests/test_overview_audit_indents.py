"""Tests for unified dashboard metrics, dev-only demo seed, audit logs, and indents."""

from __future__ import annotations

from collections.abc import Generator
from datetime import date, timedelta
from pathlib import Path

import pytest
from app.core.config import Settings, get_settings
from app.core.database import Base, get_db
from app.db import models  # noqa: F401
from app.main import create_app
from app.modules.authentication.supabase_client import (
    SupabaseAuthClient,
    get_supabase_auth_client,
)
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from tests.test_auth_rbac_multitenant import (
    TEST_JWT_SECRET,
    InMemoryGoTrueTransport,
    _register_verify_login,
)


def _build_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    environment: str = "test",
) -> Generator[tuple[TestClient, sessionmaker[Session]], None, None]:
    db_file = tmp_path / f"overview_{environment}.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)

    monkeypatch.setenv("ENVIRONMENT", environment)
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon-key-test")
    monkeypatch.setenv("SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
    get_settings.cache_clear()

    gotrue = InMemoryGoTrueTransport()
    test_settings = Settings(
        environment=environment,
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
    app.dependency_overrides[get_settings] = lambda: test_settings

    with TestClient(app) as client:
        yield client, session_local

    app.dependency_overrides.clear()
    get_settings.cache_clear()
    engine.dispose()


@pytest.fixture()
def test_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[TestClient, sessionmaker[Session]], None, None]:
    yield from _build_env(tmp_path, monkeypatch, environment="test")


@pytest.fixture()
def prod_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[TestClient, sessionmaker[Session]], None, None]:
    yield from _build_env(tmp_path, monkeypatch, environment="production")


def _create_org_headers(client: TestClient, *, email: str, org_name: str) -> dict[str, str]:
    tokens = _register_verify_login(client, full_name="FinPilot Owner", email=email)
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    resp = client.post(
        "/api/v1/organizations",
        headers=headers,
        json={"name": org_name, "base_currency": "INR"},
    )
    assert resp.status_code == 201, resp.text
    org_id = resp.json()["id"]
    return {**headers, "X-Organization-ID": org_id}


def test_overview_starts_empty_then_aggregates_seeded_real_data(
    test_env: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = test_env
    headers = _create_org_headers(client, email="owner@alpha.in", org_name="Alpha Manufacturing")

    # 1. Empty tenant must return zero hardcoded stats.
    empty_resp = client.get("/api/v1/reporting/overview", headers=headers)
    assert empty_resp.status_code == 200, empty_resp.text
    empty_data = empty_resp.json()
    assert empty_data["total_sales"] == "0.00"
    assert empty_data["total_purchases"] == "0.00"
    assert empty_data["total_receivables"] == "0.00"
    assert empty_data["total_payables"] == "0.00"
    assert empty_data["pending_approvals_count"] == 0
    assert empty_data["failed_executions_count"] == 0
    assert empty_data["monthly_cashflow"] == []

    # 2. Development/test demo seed populates verifiable database records.
    seed_resp = client.post("/api/v1/reporting/demo-seed", headers=headers)
    assert seed_resp.status_code == 200, seed_resp.text
    seed_payload = seed_resp.json()
    assert seed_payload["seeded"] is True

    overview = seed_payload["overview"]
    assert float(overview["total_sales"]) > 0
    assert float(overview["total_purchases"]) > 0
    assert float(overview["total_receivables"]) > 0
    assert float(overview["total_payables"]) > 0
    assert overview["pending_approvals_count"] >= 1
    assert overview["failed_executions_count"] >= 1
    assert overview["reconciliation_status"]["bank_total_transactions"] >= 1
    assert overview["reconciliation_status"]["gst_latest_period"] is not None
    assert len(overview["upcoming_obligations"]) >= 3
    assert len(overview["recent_activity"]) >= 1
    assert len(overview["monthly_cashflow"]) >= 1

    # 3. Re-seeding on non-empty tenant is safely idempotent.
    second_seed = client.post("/api/v1/reporting/demo-seed", headers=headers)
    assert second_seed.status_code == 200
    assert second_seed.json()["seeded"] is False


def test_demo_seed_blocked_in_production_environment(
    prod_env: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = prod_env
    headers = _create_org_headers(client, email="owner@prod.in", org_name="Prod Corp")
    resp = client.post("/api/v1/reporting/demo-seed", headers=headers)
    assert resp.status_code == 403


def test_audit_logs_filter_sort_paginate_and_isolate_tenants(
    test_env: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = test_env
    org_a = _create_org_headers(client, email="a@tenant.in", org_name="Tenant A")
    org_b = _create_org_headers(client, email="b@tenant.in", org_name="Tenant B")

    assert client.post("/api/v1/reporting/demo-seed", headers=org_a).status_code == 200

    # Org A gets paginated & searchable audit logs.
    page1 = client.get("/api/v1/audit/logs?page=1&page_size=5&sort_dir=desc", headers=org_a)
    assert page1.status_code == 200, page1.text
    p1_data = page1.json()
    assert p1_data["total"] >= 1
    assert len(p1_data["items"]) >= 1

    filtered = client.get("/api/v1/audit/logs?search=demo", headers=org_a)
    assert filtered.status_code == 200
    assert any("demo" in item["action"] for item in filtered.json()["items"])

    # Org B remains completely isolated (cannot see Org A's demo_seeded or any Org A events).
    org_b_logs = client.get("/api/v1/audit/logs", headers=org_b)
    assert org_b_logs.status_code == 200
    b_items = org_b_logs.json()["items"]
    assert all(item["organization_id"] == org_b["X-Organization-ID"] for item in b_items)
    assert not any(item["action"] == "system.demo_seeded" for item in b_items)


def test_material_indent_validation_creation_and_decision(
    test_env: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = test_env
    headers = _create_org_headers(client, email="plant@indents.in", org_name="Plant Ops Ltd")

    bad_resp = client.post(
        "/api/v1/accounting/material-indents",
        headers=headers,
        json={
            "order_number": "MI-1",
            "department": "Production",
            "required_by_date": (date.today() + timedelta(days=5)).isoformat(),
            "item_description": "Copper Busbar",
            "unit": "Kg",
            "quantity": "0",
            "estimated_unit_price": "950",
        },
    )
    assert bad_resp.status_code == 422

    create_resp = client.post(
        "/api/v1/accounting/material-indents",
        headers=headers,
        json={
            "order_number": "mi-2026-042",
            "department": "Maintenance",
            "required_by_date": (date.today() + timedelta(days=5)).isoformat(),
            "item_description": "Industrial Bearing SKF-6205",
            "unit": "Nos",
            "quantity": "12",
            "estimated_unit_price": "450",
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    created = create_resp.json()
    assert created["order_number"] == "MI-2026-042"
    assert created["status"] == "pending_review"
    assert float(created["total_amount"]) == 5400.0

    list_resp = client.get("/api/v1/accounting/material-indents", headers=headers)
    assert list_resp.status_code == 200
    assert len(list_resp.json()) == 1

    approve_resp = client.post(
        f"/api/v1/accounting/material-indents/{created['id']}/decision",
        headers=headers,
        json={"approve": True},
    )
    assert approve_resp.status_code == 200
    assert approve_resp.json()["status"] == "approved"

    logs = client.get("/api/v1/audit/logs?resource_type=trade_order", headers=headers).json()
    actions = {item["action"] for item in logs["items"]}
    assert "material_indent.created" in actions
    assert "material_indent.decided" in actions
