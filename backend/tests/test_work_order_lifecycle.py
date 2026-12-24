"""End-to-end Work-Order-to-Billing lifecycle tests: tasks, photos, revisions, & billing."""

from __future__ import annotations

import sys
from collections.abc import Generator
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "tally-agent" / "src"))
sys.path.insert(0, str(REPO_ROOT / "tally-agent" / "tests"))

from app.core.config import Settings, get_settings  # noqa: E402
from app.core.database import Base, get_db  # noqa: E402
from app.db import models  # noqa: E402, F401
from app.main import create_app  # noqa: E402
from app.modules.authentication.supabase_client import (  # noqa: E402
    SupabaseAuthClient,
    get_supabase_auth_client,
)
from app.modules.documents.router import get_ocr_engine  # noqa: E402
from app.modules.integrations.models import TallyCommandType  # noqa: E402
from app.modules.work_orders.models import (  # noqa: E402
    MeasurementSheetStatus,
    WorkOrderActivityStatus,
    WorkOrderBillingStatus,
    WorkOrderProjectStatus,
)
from mock_tally_server import MockTallyServer, MockTallyState  # noqa: E402
from tally_agent.agent import TallyAgentRunner  # noqa: E402
from tally_agent.cloud_client import FinPilotCloudClient  # noqa: E402
from tally_agent.config import AgentSettings  # noqa: E402
from tally_agent.tally_client import LocalTallyClient  # noqa: E402

from tests.synthetic_docs import _render_text_to_pdf_bytes  # noqa: E402
from tests.test_auth_rbac_multitenant import (  # noqa: E402
    TEST_JWT_SECRET,
    InMemoryGoTrueTransport,
    _register_verify_login,
)
from tests.test_document_intelligence import SyntheticOCREngine  # noqa: E402
from tests.test_sales_purchase_automation import _FastApiAppTransport  # noqa: E402


def _make_png_bytes(tmp_path: Path) -> bytes:
    p = tmp_path / "site_sample.png"
    Image.new("RGB", (32, 32), color=(40, 120, 200)).save(p)
    return p.read_bytes()


@pytest.fixture()
def wo_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[TestClient, Path], None, None]:
    db_file = tmp_path / "work_orders.db"
    storage_dir = tmp_path / "wo_store"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)

    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon-key-test")
    monkeypatch.setenv("SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.setenv("DOCUMENT_STORAGE_DIR", str(storage_dir))
    get_settings.cache_clear()

    gotrue = InMemoryGoTrueTransport()
    test_settings = Settings(
        environment="test",
        supabase_url="https://example.supabase.co",
        supabase_anon_key="anon-key-test",
        supabase_jwt_secret=TEST_JWT_SECRET,
        document_storage_dir=str(storage_dir),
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
    app.dependency_overrides[get_ocr_engine] = lambda: SyntheticOCREngine()
    app.dependency_overrides[get_settings] = lambda: test_settings

    with TestClient(app) as client:
        yield client, tmp_path

    app.dependency_overrides.clear()
    get_settings.cache_clear()
    engine.dispose()


def _bootstrap_wo_team(
    client: TestClient, tmp_path: Path, tally_url: str
) -> tuple[dict[str, dict[str, str]], dict[str, str], str, TallyAgentRunner]:
    owner = _register_verify_login(client, full_name="Owner Manager", email="owner@wo.example")
    owner_h = {"Authorization": f"Bearer {owner['access_token']}"}
    org_id = client.post(
        "/api/v1/organizations", headers=owner_h, json={"name": "FieldOps Corp"}
    ).json()["id"]
    owner_org_h = {**owner_h, "X-Organization-ID": org_id}

    headers_by_user: dict[str, dict[str, str]] = {"owner": owner_org_h}
    user_ids: dict[str, str] = {"owner": owner["user"]["id"]}

    specs = [
        ("accountant", "accountant", "acct@wo.example"),
        ("reviewer", "reviewer", "rev@wo.example"),
        ("checker", "checker", "chk@wo.example"),
        ("emp_a", "employee", "emp_a@wo.example"),
        ("emp_b", "employee", "emp_b@wo.example"),
    ]
    for key, role, email in specs:
        inv = client.post(
            "/api/v1/users/invitations",
            headers=owner_org_h,
            json={"email": email, "role": role},
        ).json()
        sess = _register_verify_login(client, full_name=key.title(), email=email)
        assert (
            client.post(
                "/api/v1/users/invitations/accept",
                headers={"Authorization": f"Bearer {sess['access_token']}"},
                json={"token": inv["invite_token"]},
            ).status_code
            == 200
        )
        headers_by_user[key] = {
            "Authorization": f"Bearer {sess['access_token']}",
            "X-Organization-ID": org_id,
        }
        user_ids[key] = sess["user"]["id"]

    reg = client.post(
        "/api/v1/integrations/tally/connections",
        headers=owner_org_h,
        json={"name": "WO Tally Connector"},
    ).json()
    conn_id = reg["connection"]["id"]
    host, port = tally_url.removeprefix("http://").split(":")
    settings = AgentSettings(
        finpilot_api_base_url="http://testserver/api/v1",
        finpilot_connection_id=conn_id,
        finpilot_agent_token=SecretStr(reg["agent_token"]),
        tally_host=f"http://{host}",
        tally_port=int(port),
        tally_timeout_seconds=1.0,
        tally_max_retries=2,
        tally_retry_backoff_seconds=0.02,
        execution_log_path=tmp_path / "wo_agent.jsonl",
    )
    runner = TallyAgentRunner(
        settings=settings,
        cloud_client=FinPilotCloudClient(settings=settings, transport=_FastApiAppTransport(client)),
        tally_client=LocalTallyClient(
            base_url=settings.tally_base_url,
            timeout_seconds=1.0,
            max_retries=2,
            backoff_seconds=0.02,
        ),
    )
    client.post(
        "/api/v1/integrations/tally/sync-jobs",
        headers=owner_org_h,
        json={
            "connection_id": conn_id,
            "operation": TallyCommandType.FETCH_CHART_OF_ACCOUNTS.value,
        },
    )
    runner.run_once()
    return headers_by_user, user_ids, conn_id, runner


def test_complete_work_order_to_billing_lifecycle(
    wo_env: tuple[TestClient, Path],
) -> None:
    client, tmp_path = wo_env
    state = MockTallyState()
    today = date.today()

    with MockTallyServer(state) as server:
        users, user_ids, _, runner = _bootstrap_wo_team(client, tmp_path, server.url)
        owner_h = users["owner"]
        acct_h = users["accountant"]
        rev_h = users["reviewer"]
        chk_h = users["checker"]
        emp_a_h = users["emp_a"]
        emp_b_h = users["emp_b"]

        # Enable email channel for customer payment reminders later
        assert (
            client.put(
                "/api/v1/accounting/automation/channels",
                headers=users["owner"],
                json={
                    "channel_type": "email",
                    "is_enabled": True,
                    "inbox_address": "billing@fieldops.example",
                },
            ).status_code
            == 200
        )

        # 1. Upload Work Order PDF -> extracts customer, scope, quantities, pricing, Draft SO
        wo_text = (
            "WORK ORDER\n"
            f"WO No: WO-SOLAR-2026\n"
            f"Date: {today.isoformat()}\n"
            "Payment Terms: Net 15\n"
            "Customer Name: Acme Customer Ltd\n"
            "Customer GSTIN: 27AAACA1234A1Z5\n"
            "Scope of Work: Rooftop solar panel installation and inverter commissioning\n"
            "Item: Solar Panel Installation | 854140 | 10 | 2000.00 | 20000.00\n"
            "Item: Inverter Commissioning | 850440 | 2 | 5000.00 | 10000.00\n"
            "Subtotal: 30000.00\n"
            "Total Amount: 30000.00\n"
        )
        wo_pdf = _render_text_to_pdf_bytes(wo_text)
        up = client.post(
            "/api/v1/work-orders/upload",
            headers=acct_h,
            data={"customer_email": "ap@acme.example"},
            files={"file": ("wo_solar.pdf", wo_pdf, "application/pdf")},
        )
        assert up.status_code == 201, up.text
        proj = up.json()
        proj_id = proj["id"]
        assert proj["work_order_number"] == "WO-SOLAR-2026"
        assert proj["customer_name"] == "Acme Customer Ltd"
        assert "Rooftop solar" in proj["scope_of_work"]
        assert proj["draft_sales_order_id"] is not None
        assert proj["status"] == WorkOrderProjectStatus.PENDING_SALES_ORDER_REVIEW.value
        assert len(proj["activities"]) == 0  # Requires human review before generating checklist!

        # 2. Human review approves Draft Sales Order -> Activity checklist generated
        rev_so = client.post(
            f"/api/v1/work-orders/projects/{proj_id}/review-sales-order",
            headers=owner_h,
            json={"approve": True, "comment": "Scope verified", "default_activity_due_days": 5},
        )
        assert rev_so.status_code == 200, rev_so.text
        proj_active = rev_so.json()
        assert proj_active["status"] == WorkOrderProjectStatus.IN_PROGRESS.value
        assert len(proj_active["activities"]) == 2
        act1, act2 = proj_active["activities"]

        # 3. Assign tasks to Employee A, then Reassign Activity 2 to Employee B
        overdue_dt = (today - timedelta(days=2)).isoformat()
        assert (
            client.post(
                f"/api/v1/work-orders/activities/{act1['id']}/assign",
                headers=acct_h,
                json={"employee_user_id": user_ids["emp_a"], "due_date": overdue_dt},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/work-orders/activities/{act2['id']}/assign",
                headers=acct_h,
                json={"employee_user_id": user_ids["emp_a"], "due_date": today.isoformat()},
            ).status_code
            == 200
        )
        # Reassign Activity 2 -> Employee B
        reasg = client.post(
            f"/api/v1/work-orders/activities/{act2['id']}/assign",
            headers=acct_h,
            json={
                "employee_user_id": user_ids["emp_b"],
                "due_date": today.isoformat(),
                "notes": "Reassigned to Electrical Specialist B",
            },
        )
        assert reasg.status_code == 200
        assert reasg.json()["assigned_employee_id"] == user_ids["emp_b"]

        # Employee A can NO LONGER modify reassigned Activity 2
        assert (
            client.patch(
                f"/api/v1/work-orders/activities/{act2['id']}/progress",
                headers=emp_a_h,
                json={"completed_quantity": 1},
            ).status_code
            == 403
        )

        # Verify Employee B received assignment notification
        emp_b_notifs = client.get("/api/v1/notifications", headers=emp_b_h).json()
        assert any(n["event_type"] == "work_order.task_assigned" for n in emp_b_notifs)

        # 4. Trigger overdue task reminders -> sent once, duplicates prevented on repeat call
        rem1 = client.post(
            f"/api/v1/work-orders/projects/{proj_id}/reminders/pending",
            headers=acct_h,
            json={"as_of_date": today.isoformat(), "include_upcoming": False},
        )
        assert rem1.status_code == 200
        assert rem1.json()["reminded_count"] == 2
        emp_a_notifs = client.get("/api/v1/notifications", headers=emp_a_h).json()
        assert any(n["event_type"] == "work_order.task_overdue_reminder" for n in emp_a_notifs)

        rem_dup = client.post(
            f"/api/v1/work-orders/projects/{proj_id}/reminders/pending",
            headers=acct_h,
            json={"as_of_date": today.isoformat(), "include_upcoming": False},
        )
        assert rem_dup.json()["reminded_count"] == 0
        assert rem_dup.json()["skipped_duplicate_count"] == 2

        # 5. Employee Mobile Interface: inspect my-tasks, update qty/remarks, & upload site photos
        my_a = client.get("/api/v1/work-orders/my-tasks", headers=emp_a_h).json()
        assert len(my_a) == 1 and my_a[0]["id"] == act1["id"]

        png_bytes = _make_png_bytes(tmp_path)
        photo_res = client.post(
            f"/api/v1/work-orders/activities/{act1['id']}/photos",
            headers=emp_a_h,
            data={"caption": "Roof mounting complete"},
            files={"file": ("roof.png", png_bytes, "image/png")},
        )
        assert photo_res.status_code == 201
        photo_id = photo_res.json()["id"]
        assert (
            client.get(f"/api/v1/work-orders/photos/{photo_id}", headers=acct_h).content
            == png_bytes
        )

        # Employee A completes 8 units first (partial for initial measurement)
        assert (
            client.patch(
                f"/api/v1/work-orders/activities/{act1['id']}/progress",
                headers=emp_a_h,
                json={
                    "status": WorkOrderActivityStatus.IN_PROGRESS.value,
                    "completed_quantity": 8,
                    "remarks": "8/10 panels mounted",
                },
            ).status_code
            == 200
        )
        assert (
            client.patch(
                f"/api/v1/work-orders/activities/{act2['id']}/progress",
                headers=emp_b_h,
                json={
                    "status": WorkOrderActivityStatus.COMPLETED.value,
                    "completed_quantity": 2,
                    "remarks": "Inverters commissioned",
                },
            ).status_code
            == 200
        )

        # 6. Measurement Sheet Rev 1 -> Rejected by Manager -> blocked from billing!
        ms1 = client.post(
            f"/api/v1/work-orders/projects/{proj_id}/measurements",
            headers=acct_h,
            json={"gst_rate": 18, "notes": "First site inspection"},
        )
        assert ms1.status_code == 201, ms1.text
        ms1_id = ms1.json()["id"]
        assert ms1.json()["revision_number"] == 1
        assert ms1.json()["taxable_amount"] == "26000.0000"  # 8*2000 + 2*5000

        rej_ms1 = client.post(
            f"/api/v1/work-orders/measurements/{ms1_id}/decision",
            headers=owner_h,
            json={"approve": False, "reason": "Complete remaining 2 panels before billing"},
        )
        assert rej_ms1.status_code == 200
        assert rej_ms1.json()["status"] == MeasurementSheetStatus.REJECTED.value

        # Cannot bill a rejected measurement sheet
        assert (
            client.post(
                f"/api/v1/work-orders/measurements/{ms1_id}/generate-invoice",
                headers=acct_h,
                json={},
            ).status_code
            == 422
        )

        # 7. Employee finishes remaining 2 panels -> Revised Measurement Sheet Rev 2 -> Approved!
        assert (
            client.patch(
                f"/api/v1/work-orders/activities/{act1['id']}/progress",
                headers=emp_a_h,
                json={
                    "status": WorkOrderActivityStatus.COMPLETED.value,
                    "completed_quantity": 10,
                    "remarks": "All 10 panels complete",
                },
            ).status_code
            == 200
        )
        ms2 = client.post(
            f"/api/v1/work-orders/projects/{proj_id}/measurements",
            headers=acct_h,
            json={"gst_rate": 18, "notes": "Final 100% completion revision"},
        )
        assert ms2.status_code == 201
        ms2_id = ms2.json()["id"]
        assert ms2.json()["revision_number"] == 2
        assert ms2.json()["taxable_amount"] == "30000.0000"
        assert ms2.json()["total_amount"] == "35400.0000"

        app_ms2 = client.post(
            f"/api/v1/work-orders/measurements/{ms2_id}/decision",
            headers=owner_h,
            json={"approve": True, "comment": "100% quantities verified against site photos"},
        )
        assert app_ms2.status_code == 200
        assert app_ms2.json()["status"] == MeasurementSheetStatus.APPROVED.value

        # 8. Draft Sales Invoice -> Rejected first -> Revised Draft -> Reviewer & Checker -> Tally!
        b1 = client.post(
            f"/api/v1/work-orders/measurements/{ms2_id}/generate-invoice",
            headers=acct_h,
            json={"invoice_number": "INV-WO-BAD-1"},
        )
        assert b1.status_code == 201, b1.text
        assert b1.json()["status"] == WorkOrderBillingStatus.PENDING_REVIEWER.value

        rej_b1 = client.post(
            f"/api/v1/work-orders/billings/{b1.json()['id']}/reject",
            headers=rev_h,
            json={"reason": "Use final customer PO invoice number INV-WO-FINAL-1"},
        )
        assert rej_b1.status_code == 200
        assert rej_b1.json()["status"] == WorkOrderBillingStatus.REJECTED.value

        b2 = client.post(
            f"/api/v1/work-orders/measurements/{ms2_id}/generate-invoice",
            headers=acct_h,
            json={"invoice_number": "INV-WO-FINAL-1"},
        )
        assert b2.status_code == 201, b2.text
        b2_id = b2.json()["id"]

        assert (
            client.post(
                f"/api/v1/work-orders/billings/{b2_id}/reviewer-approve",
                headers=rev_h,
                json={"comment": "Matches approved Rev 2 measurement"},
            ).status_code
            == 200
        )
        # Self-approval prevention
        assert (
            client.post(
                f"/api/v1/work-orders/billings/{b2_id}/checker-approve",
                headers={**rev_h, "Idempotency-Key": "wo-self-chk"},
                json={},
            ).status_code
            == 403
        )
        chk_res = client.post(
            f"/api/v1/work-orders/billings/{b2_id}/checker-approve",
            headers={**chk_h, "Idempotency-Key": "wo-chk-01"},
            json={"comment": "Approved for customer billing & AR tracking"},
        )
        assert chk_res.status_code == 200, chk_res.text
        assert chk_res.json()["aging_invoice_id"] is not None

        # Execute Tally Sales voucher job against MockTallyServer
        runner.run_once()
        assert any(v["voucher_type"] == "Sales" for v in state.imported_vouchers)

        # 9. Verify Project progress 100%, Receivable tracking, & Payment Reminder scheduling
        proj_final = client.get(f"/api/v1/work-orders/projects/{proj_id}", headers=acct_h).json()
        assert proj_final["status"] == WorkOrderProjectStatus.BILLED.value
        assert proj_final["completion_percentage"] == 100.0
        final_bill = next(b for b in proj_final["billings"] if b["id"] == b2_id)
        assert final_bill["status"] == WorkOrderBillingStatus.POSTED.value
        assert final_bill["receivable_aging"]["outstanding_amount"] == "35400.0000"

        rem_pay = client.post(
            f"/api/v1/work-orders/billings/{b2_id}/schedule-reminder",
            headers=acct_h,
            json={
                "channel": "email",
                "recipient": "ap@acme.example",
                "reminder_kind": "upcoming",
            },
        )
        assert rem_pay.status_code == 201, rem_pay.text
        assert rem_pay.json()["reminder"]["status"] == "scheduled"
