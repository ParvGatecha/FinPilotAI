"""Tests for Receivables & Payables Aging, Payment Terms, Reminders, and PDF/XLSX Statements."""

from __future__ import annotations

import io
import sys
import uuid
from collections.abc import Generator
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
import pymupdf as fitz
import pytest
from fastapi.testclient import TestClient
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
from app.modules.integrations.models import (  # noqa: E402
    TallyCommandType,
    TallyVoucher,
    TallyVoucherPostingStatus,
    TallyVoucherType,
)
from app.modules.reporting.models import AgingBucket, ReminderStatus  # noqa: E402
from app.modules.reporting.router import get_reminder_delivery_client  # noqa: E402
from mock_tally_server import MockTallyServer, MockTallyState  # noqa: E402
from tally_agent.agent import TallyAgentRunner  # noqa: E402
from tally_agent.cloud_client import FinPilotCloudClient  # noqa: E402
from tally_agent.config import AgentSettings  # noqa: E402
from tally_agent.tally_client import LocalTallyClient  # noqa: E402

from tests.test_auth_rbac_multitenant import (  # noqa: E402
    TEST_JWT_SECRET,
    InMemoryGoTrueTransport,
    _register_verify_login,
)
from tests.test_sales_purchase_automation import _FastApiAppTransport  # noqa: E402


class FakeReminderDeliveryClient:
    """In-memory Email & WhatsApp Business capture for testing reminder dispatch/cancellation."""

    def __init__(self) -> None:
        self.sent_emails: list[dict[str, Any]] = []
        self.sent_whatsapp: list[dict[str, Any]] = []

    def send_email(
        self,
        *,
        from_address: str,
        to_address: str,
        subject: str,
        body: str,
        metadata: dict[str, Any],
    ) -> dict[str, Any]:
        payload = {
            "from": from_address,
            "to": to_address,
            "subject": subject,
            "body": body,
            "metadata": metadata,
        }
        self.sent_emails.append(payload)
        return {**payload, "status": "sent"}

    def send_whatsapp(
        self,
        *,
        phone_number_id: str,
        to_phone: str,
        message: str,
        metadata: dict[str, Any],
    ) -> dict[str, Any]:
        payload = {
            "phone_number_id": phone_number_id,
            "to": to_phone,
            "message": message,
            "metadata": metadata,
        }
        self.sent_whatsapp.append(payload)
        return {**payload, "status": "sent"}


@pytest.fixture()
def aging_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[
    tuple[TestClient, sessionmaker[Session], FakeReminderDeliveryClient, Path],
    None,
    None,
]:
    db_file = tmp_path / "aging.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)

    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon-key-test")
    monkeypatch.setenv("SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
    get_settings.cache_clear()

    gotrue = InMemoryGoTrueTransport()
    fake_delivery = FakeReminderDeliveryClient()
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
    app.dependency_overrides[get_reminder_delivery_client] = lambda: fake_delivery
    app.dependency_overrides[get_settings] = lambda: test_settings

    with TestClient(app) as client:
        yield client, session_local, fake_delivery, tmp_path

    app.dependency_overrides.clear()
    get_settings.cache_clear()
    engine.dispose()


def _bootstrap_org(
    client: TestClient, tmp_path: Path, tally_url: str
) -> tuple[dict[str, str], str, str, TallyAgentRunner]:
    owner = _register_verify_login(client, full_name="Owner", email="owner@aging.example")
    owner_h = {"Authorization": f"Bearer {owner['access_token']}"}
    org_id = client.post(
        "/api/v1/organizations", headers=owner_h, json={"name": "Aging Metrics Org"}
    ).json()["id"]
    org_h = {**owner_h, "X-Organization-ID": org_id}

    reg = client.post(
        "/api/v1/integrations/tally/connections",
        headers=org_h,
        json={"name": "Aging Tally Bridge"},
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
        execution_log_path=tmp_path / "aging_agent.jsonl",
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
        headers=org_h,
        json={
            "connection_id": conn_id,
            "operation": TallyCommandType.FETCH_CHART_OF_ACCOUNTS.value,
        },
    )
    runner.run_once()
    return org_h, org_id, conn_id, runner


def test_aging_buckets_payment_terms_reminders_and_statements(
    aging_env: tuple[TestClient, sessionmaker[Session], FakeReminderDeliveryClient, Path],
) -> None:
    client, session_local, fake_delivery, tmp_path = aging_env
    state = MockTallyState()
    today = date.today()

    with MockTallyServer(state) as server:
        org_h, org_id, conn_id, _ = _bootstrap_org(client, tmp_path, server.url)
        org_uuid = uuid.UUID(org_id)
        conn_uuid = uuid.UUID(conn_id)

        def seed_voucher(
            *,
            ref: str,
            vtype: TallyVoucherType,
            vdate: date,
            party: str,
            amt: Decimal,
            narration: str,
        ) -> None:
            with session_local() as db:
                db.add(
                    TallyVoucher(
                        organization_id=org_uuid,
                        connection_id=conn_uuid,
                        direction="inbound",
                        voucher_type=vtype,
                        voucher_number=ref,
                        external_reference=ref,
                        voucher_date=vdate,
                        party_ledger_name=party,
                        narration=narration,
                        total_amount=amt,
                        entries=[
                            {"ledger_name": party, "amount": f"{amt:.2f}", "is_debit": True},
                            {
                                "ledger_name": "Sales Account",
                                "amount": f"{amt:.2f}",
                                "is_debit": False,
                            },
                        ],
                        posting_status=TallyVoucherPostingStatus.SYNCED,
                    )
                )
                db.commit()

        # 1. Fully paid invoice (10,000 paid in full via Receipt RCP-FULL-1)
        seed_voucher(
            ref="INV-PAID-01",
            vtype=TallyVoucherType.SALES,
            vdate=today - timedelta(days=40),
            party="Acme Customer Ltd",
            amt=Decimal("10000.00"),
            narration="Terms: Net 15",
        )
        seed_voucher(
            ref="RCP-FULL-1",
            vtype=TallyVoucherType.RECEIPT,
            vdate=today - timedelta(days=20),
            party="Acme Customer Ltd",
            amt=Decimal("10000.00"),
            narration="Full settlement against INV-PAID-01",
        )

        # 2. Partially paid invoice (12,000 invoice, 4,500 received -> 7,500 outstanding)
        #    Due date = (today - 30) + Net 15 => 15 days overdue => 0_30 bucket
        seed_voucher(
            ref="INV-PART-02",
            vtype=TallyVoucherType.SALES,
            vdate=today - timedelta(days=30),
            party="Acme Customer Ltd",
            amt=Decimal("12000.00"),
            narration="Payment terms: Net 15",
        )
        seed_voucher(
            ref="RCP-PART-2",
            vtype=TallyVoucherType.RECEIPT,
            vdate=today - timedelta(days=10),
            party="Acme Customer Ltd",
            amt=Decimal("4500.00"),
            narration="Partial advance for INV-PART-02",
        )

        # 3. Different payment terms & remaining 4 aging buckets:
        #    - Upcoming / Not Due: invoice today - 10, Terms Net 15 => due in 5 days
        seed_voucher(
            ref="INV-UPCOMING-03",
            vtype=TallyVoucherType.SALES,
            vdate=today - timedelta(days=10),
            party="Acme Customer Ltd",
            amt=Decimal("5000.00"),
            narration="Terms: Net 15",
        )
        #    - 31-60 bucket: Due on Receipt, date today - 45 => 45 days overdue
        seed_voucher(
            ref="INV-45D-04",
            vtype=TallyVoucherType.SALES,
            vdate=today - timedelta(days=45),
            party="Zenith Traders",
            amt=Decimal("8000.00"),
            narration="Terms: Due on Receipt",
        )
        #    - 61-90 bucket: Net 30, date today - 105 => 75 days overdue
        seed_voucher(
            ref="INV-75D-05",
            vtype=TallyVoucherType.SALES,
            vdate=today - timedelta(days=105),
            party="Zenith Traders",
            amt=Decimal("9000.00"),
            narration="Terms: Net 30",
        )
        #    - Above 90 bucket: Net 45, date today - 150 => 105 days overdue
        seed_voucher(
            ref="INV-105D-06",
            vtype=TallyVoucherType.SALES,
            vdate=today - timedelta(days=150),
            party="Acme Customer Ltd",
            amt=Decimal("15000.00"),
            narration="Terms: Net 45",
        )

        # 4. Vendor Payable bill (Net 60, date today - 80 => 20 days overdue in 0_30 bucket)
        seed_voucher(
            ref="BILL-VEN-01",
            vtype=TallyVoucherType.PURCHASE,
            vdate=today - timedelta(days=80),
            party="Beta Vendor LLP",
            amt=Decimal("6000.00"),
            narration="Terms: Net 60",
        )

        # Sync Tally -> Aging engine
        sync_res = client.post(
            "/api/v1/reporting/aging/sync",
            headers=org_h,
            json={"tally_connection_id": conn_id, "refresh_from_tally": False},
        )
        assert sync_res.status_code == 200, sync_res.text
        dash = sync_res.json()

        recs = {i["invoice_number"]: i for i in dash["outstanding_receivables"]}
        pays = {i["invoice_number"]: i for i in dash["outstanding_payables"]}

        # Verify paid, partial, terms/due dates, overdue days & all 5 aging buckets
        assert recs["INV-PAID-01"]["status"] == "paid"
        assert recs["INV-PAID-01"]["outstanding_amount"] == "0.0000"

        assert recs["INV-PART-02"]["status"] == "partially_paid"
        assert recs["INV-PART-02"]["paid_amount"] == "4500.0000"
        assert recs["INV-PART-02"]["outstanding_amount"] == "7500.0000"
        assert recs["INV-PART-02"]["payment_terms_days"] == 15
        assert recs["INV-PART-02"]["overdue_days"] == 15
        assert recs["INV-PART-02"]["aging_bucket"] == AgingBucket.DAYS_0_30.value

        assert recs["INV-UPCOMING-03"]["aging_bucket"] == AgingBucket.NOT_DUE.value
        assert recs["INV-UPCOMING-03"]["days_until_due"] == 5

        assert recs["INV-45D-04"]["payment_terms_days"] == 0
        assert recs["INV-45D-04"]["overdue_days"] == 45
        assert recs["INV-45D-04"]["aging_bucket"] == AgingBucket.DAYS_31_60.value

        assert recs["INV-75D-05"]["overdue_days"] == 75
        assert recs["INV-75D-05"]["aging_bucket"] == AgingBucket.DAYS_61_90.value

        assert recs["INV-105D-06"]["payment_terms_days"] == 45
        assert recs["INV-105D-06"]["overdue_days"] == 105
        assert recs["INV-105D-06"]["aging_bucket"] == AgingBucket.ABOVE_90.value

        assert pays["BILL-VEN-01"]["payment_terms_days"] == 60
        assert pays["BILL-VEN-01"]["overdue_days"] == 20
        assert pays["BILL-VEN-01"]["aging_bucket"] == AgingBucket.DAYS_0_30.value

        # Verify Customer Aging, Vendor Aging, Payment History, Upcoming & Overdue Alerts
        rs = dash["receivable_summary"]
        assert Decimal(rs["not_due"]) == Decimal("5000.00")
        assert Decimal(rs["days_0_30"]) == Decimal("7500.00")
        assert Decimal(rs["days_31_60"]) == Decimal("8000.00")
        assert Decimal(rs["days_61_90"]) == Decimal("9000.00")
        assert Decimal(rs["above_90"]) == Decimal("15000.00")
        assert Decimal(rs["total_outstanding"]) == Decimal("44500.00")

        assert len(dash["customer_aging"]) == 2
        assert len(dash["vendor_aging"]) == 1
        assert len(dash["payment_history"]) == 2
        assert {a["invoice_number"] for a in dash["upcoming_alerts"]} == {"INV-UPCOMING-03"}
        assert {"INV-PART-02", "INV-45D-04", "INV-75D-05", "INV-105D-06", "BILL-VEN-01"} <= {
            a["invoice_number"] for a in dash["overdue_alerts"]
        }

        # 5. Reminder channel check: fails before configuring Email & WhatsApp
        unconf = client.post(
            "/api/v1/reporting/aging/reminders",
            headers=org_h,
            json={
                "aging_invoice_id": recs["INV-105D-06"]["id"],
                "channel": "email",
                "recipient": "ap@acme.example",
                "reminder_kind": "overdue",
            },
        )
        assert unconf.status_code == 400
        assert unconf.json()["code"] == "CHANNEL_NOT_CONFIGURED"

        # Configure Email & WhatsApp Business channels
        for ch_payload in (
            {
                "channel_type": "email",
                "is_enabled": True,
                "inbox_address": "collections@finpilot.ai",
            },
            {
                "channel_type": "whatsapp_business",
                "is_enabled": True,
                "whatsapp_phone_number_id": "wa-collections-01",
            },
        ):
            assert (
                client.put(
                    "/api/v1/accounting/automation/channels",
                    headers=org_h,
                    json=ch_payload,
                ).status_code
                == 200
            )

        # Cannot schedule reminder for already paid invoice
        paid_rem = client.post(
            "/api/v1/reporting/aging/reminders",
            headers=org_h,
            json={
                "aging_invoice_id": recs["INV-PAID-01"]["id"],
                "channel": "email",
                "recipient": "ap@acme.example",
            },
        )
        assert paid_rem.status_code == 422

        # Schedule Email reminder for INV-105D-06 (remains unpaid -> will send)
        r1 = client.post(
            "/api/v1/reporting/aging/reminders",
            headers=org_h,
            json={
                "aging_invoice_id": recs["INV-105D-06"]["id"],
                "channel": "email",
                "recipient": "ap@acme.example",
                "reminder_kind": "overdue",
            },
        )
        assert r1.status_code == 201

        # Duplicate reminder prevention (same invoice, channel, kind, date -> 409)
        dup_r1 = client.post(
            "/api/v1/reporting/aging/reminders",
            headers=org_h,
            json={
                "aging_invoice_id": recs["INV-105D-06"]["id"],
                "channel": "email",
                "recipient": "ap@acme.example",
                "reminder_kind": "overdue",
            },
        )
        assert dup_r1.status_code == 409

        # Schedule WhatsApp reminder for INV-45D-04, AND another WhatsApp for INV-75D-05
        assert (
            client.post(
                "/api/v1/reporting/aging/reminders",
                headers=org_h,
                json={
                    "aging_invoice_id": recs["INV-45D-04"]["id"],
                    "channel": "whatsapp_business",
                    "recipient": "+919800001111",
                    "reminder_kind": "overdue",
                },
            ).status_code
            == 201
        )
        r_wa_unpaid = client.post(
            "/api/v1/reporting/aging/reminders",
            headers=org_h,
            json={
                "aging_invoice_id": recs["INV-75D-05"]["id"],
                "channel": "whatsapp_business",
                "recipient": "+919800001111",
                "reminder_kind": "overdue",
            },
        )
        assert r_wa_unpaid.status_code == 201

        # Payment is recorded in Tally for INV-45D-04 AFTER scheduling reminder!
        seed_voucher(
            ref="RCP-LATE-45D",
            vtype=TallyVoucherType.RECEIPT,
            vdate=today,
            party="Zenith Traders",
            amt=Decimal("8000.00"),
            narration="Cleared INV-45D-04",
        )

        # Process due reminders -> Email for INV-105D-06 & WA for INV-75D-05 send;
        # WA for INV-45D-04 MUST automatically stop (cancelled_paid)!
        proc = client.post("/api/v1/reporting/aging/reminders/process", headers=org_h)
        assert proc.status_code == 200, proc.text
        p_body = proc.json()
        assert p_body["sent_count"] == 2
        assert p_body["stopped_paid_count"] == 1
        statuses_by_inv = {r["aging_invoice_id"]: r for r in p_body["reminders"]}
        assert statuses_by_inv[recs["INV-45D-04"]["id"]]["status"] == (
            ReminderStatus.CANCELLED_PAID.value
        )
        assert len(fake_delivery.sent_emails) == 1
        assert fake_delivery.sent_emails[0]["metadata"]["invoice_number"] == "INV-105D-06"
        assert len(fake_delivery.sent_whatsapp) == 1
        assert fake_delivery.sent_whatsapp[0]["metadata"]["invoice_number"] == "INV-75D-05"

        # 6. Customer Statements in PDF and Excel
        pdf_res = client.get(
            "/api/v1/reporting/aging/customers/Acme%20Customer%20Ltd/statement?format=pdf",
            headers=org_h,
        )
        assert pdf_res.status_code == 200
        assert pdf_res.headers["content-type"] == "application/pdf"
        assert pdf_res.content.startswith(b"%PDF")
        pdf_doc = fitz.open(stream=pdf_res.content, filetype="pdf")
        pdf_text = "\n".join(page.get_text("text") for page in pdf_doc)
        pdf_doc.close()
        assert "Acme Customer Ltd" in pdf_text
        assert "INV-105D-06" in pdf_text
        assert "INV-PART-02" in pdf_text
        assert "RCP-FULL-1" in pdf_text

        xlsx_res = client.get(
            "/api/v1/reporting/aging/customers/Acme%20Customer%20Ltd/statement?format=xlsx",
            headers=org_h,
        )
        assert xlsx_res.status_code == 200
        assert "spreadsheetml.sheet" in xlsx_res.headers["content-type"]
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_res.content))
        ws = wb["Customer Statement"]
        sheet_vals = [
            " ".join(str(c) for c in row if c is not None) for row in ws.iter_rows(values_only=True)
        ]
        wb.close()
        joined = "\n".join(sheet_vals)
        assert "Acme Customer Ltd" in joined
        assert "INV-105D-06" in joined
        assert "INV-UPCOMING-03" in joined
