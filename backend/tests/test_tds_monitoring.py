"""Comprehensive tests for TDS calculation, versioned rules, monitoring, reporting, & payments."""

from __future__ import annotations

import io
import sys
import uuid
from collections.abc import Generator
from datetime import UTC, date, datetime, timedelta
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
from app.modules.tds.models import (  # noqa: E402
    TdsDeductionStatus,
    TdsPaymentStatus,
    TdsReminderStatus,
    TdsVerificationStatus,
)
from app.modules.tds.router import get_tds_reminder_delivery_client  # noqa: E402
from mock_tally_server import MockTallyServer, MockTallyState  # noqa: E402
from tally_agent.agent import TallyAgentRunner  # noqa: E402
from tally_agent.cloud_client import FinPilotCloudClient  # noqa: E402
from tally_agent.config import AgentSettings  # noqa: E402
from tally_agent.tally_client import LocalTallyClient  # noqa: E402

from tests.test_aging_receivables_payables import FakeReminderDeliveryClient  # noqa: E402
from tests.test_auth_rbac_multitenant import (  # noqa: E402
    TEST_JWT_SECRET,
    InMemoryGoTrueTransport,
    _register_verify_login,
)
from tests.test_sales_purchase_automation import _FastApiAppTransport  # noqa: E402


@pytest.fixture()
def tds_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[
    tuple[TestClient, sessionmaker[Session], FakeReminderDeliveryClient, Path],
    None,
    None,
]:
    db_file = tmp_path / "tds.db"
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
    app.dependency_overrides[get_tds_reminder_delivery_client] = lambda: fake_delivery
    app.dependency_overrides[get_settings] = lambda: test_settings

    with TestClient(app) as client:
        yield client, session_local, fake_delivery, tmp_path

    app.dependency_overrides.clear()
    get_settings.cache_clear()
    engine.dispose()


def _invite_and_accept(
    client: TestClient,
    *,
    owner_org_headers: dict[str, str],
    email: str,
    full_name: str,
    role: str,
) -> dict[str, str]:
    inv = client.post(
        "/api/v1/users/invitations",
        headers=owner_org_headers,
        json={"email": email, "role": role},
    ).json()
    tokens = _register_verify_login(client, full_name=full_name, email=email)
    user_h = {"Authorization": f"Bearer {tokens['access_token']}"}
    client.post(
        "/api/v1/users/invitations/accept",
        headers=user_h,
        json={"token": inv["invite_token"]},
    )
    return {**user_h, "X-Organization-ID": owner_org_headers["X-Organization-ID"]}


def _bootstrap_tds_org(
    client: TestClient, tmp_path: Path, tally_url: str
) -> tuple[dict[str, dict[str, str]], str, str, TallyAgentRunner]:
    owner_t = _register_verify_login(client, full_name="Owner", email="owner@tds.example")
    owner_h = {"Authorization": f"Bearer {owner_t['access_token']}"}
    org_id = client.post(
        "/api/v1/organizations", headers=owner_h, json={"name": "TDS Compliance Corp"}
    ).json()["id"]
    org_h = {**owner_h, "X-Organization-ID": org_id}

    acct_h = _invite_and_accept(
        client,
        owner_org_headers=org_h,
        email="acct@tds.example",
        full_name="Senior Accountant",
        role="accountant",
    )
    emp_h = _invite_and_accept(
        client,
        owner_org_headers=org_h,
        email="emp@tds.example",
        full_name="Site Employee",
        role="employee",
    )
    ro_h = _invite_and_accept(
        client,
        owner_org_headers=org_h,
        email="viewer@tds.example",
        full_name="Read Only Auditor",
        role="read_only",
    )

    reg = client.post(
        "/api/v1/integrations/tally/connections",
        headers=org_h,
        json={"name": "TDS Tally Bridge"},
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
        execution_log_path=tmp_path / "tds_agent.jsonl",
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
    return (
        {"owner": org_h, "accountant": acct_h, "employee": emp_h, "read_only": ro_h},
        org_id,
        conn_id,
        runner,
    )


def test_tds_sections_rates_thresholds_duplicates_due_dates_reports_and_payments(
    tds_env: tuple[TestClient, sessionmaker[Session], FakeReminderDeliveryClient, Path],
) -> None:
    client, session_local, fake_delivery, tmp_path = tds_env
    state = MockTallyState()

    with MockTallyServer(state) as server:
        users, org_id, conn_id, _ = _bootstrap_tds_org(client, tmp_path, server.url)
        owner_h = users["owner"]
        acct_h = users["accountant"]
        emp_h = users["employee"]
        ro_h = users["read_only"]
        org_uuid = uuid.UUID(org_id)
        conn_uuid = uuid.UUID(conn_id)

        # Enable email notifications channel
        assert (
            client.put(
                "/api/v1/accounting/automation/channels",
                headers=owner_h,
                json={
                    "channel_type": "email",
                    "is_enabled": True,
                    "inbox_address": "tax@tdscompliance.example",
                },
            ).status_code
            == 200
        )

        # 1. Seed default configurable rules & publish a new version of 194J-PROF effective Jan 2027
        rules_res = client.get("/api/v1/tds/rules", headers=acct_h)
        assert rules_res.status_code == 200
        rules = rules_res.json()
        assert {r["section_code"] for r in rules} >= {"194C", "194J", "194I", "194H"}

        # Publish custom effective-dated v2 rule for 194J-PROF (10% -> 12% from 2027-01-01)
        v2_res = client.post(
            "/api/v1/tds/rules",
            headers=acct_h,
            json={
                "rule_code": "194J-PROF",
                "section_code": "194J",
                "title": "Professional Services (FY26-27 Q4 Revised Policy)",
                "effective_from": "2027-01-01",
                "rate_percent": 12.0,
                "single_transaction_threshold": 0.0,
                "annual_cumulative_threshold": 30000.0,
                "conditions": {
                    "payee_types": ["all"],
                    "ledger_keywords": ["professional", "consultancy", "legal", "audit"],
                    "narration_keywords": ["professional", "consultancy", "194j"],
                    "exclude_gst_from_base": True,
                },
            },
        )
        assert v2_res.status_code == 201, v2_res.text
        assert v2_res.json()["version"] == 2

        def seed_voucher(
            *,
            ext_ref: str,
            inv_num: str,
            vtype: TallyVoucherType,
            vdate: date,
            party: str,
            total_amt: Decimal,
            entries: list[dict[str, Any]],
            narration: str,
            party_gstin: str | None = None,
            cgst: Decimal = Decimal("0"),
            sgst: Decimal = Decimal("0"),
        ) -> uuid.UUID:
            with session_local() as db:
                row = TallyVoucher(
                    organization_id=org_uuid,
                    connection_id=conn_uuid,
                    direction="inbound",
                    voucher_type=vtype,
                    voucher_number=inv_num,
                    external_reference=ext_ref,
                    voucher_date=vdate,
                    party_ledger_name=party,
                    party_gstin=party_gstin,
                    narration=narration,
                    total_amount=total_amt,
                    cgst_amount=cgst,
                    sgst_amount=sgst,
                    entries=entries,
                    posting_status=TallyVoucherPostingStatus.SYNCED,
                )
                db.add(row)
                db.commit()
                return row.id

        # --- MONTH 1: OCTOBER 2026 (Statutory Due Date = 2026-11-07) ---
        # A. 194C-CORP (2%): Works 50,000 + 9,000 GST, TDS 1,000 in Tally (50k * 2%)
        seed_voucher(
            ext_ref="TALLY-PUR-OCT-1",
            inv_num="PUR-101",
            vtype=TallyVoucherType.PURCHASE,
            vdate=date(2026, 10, 5),
            party="BuildRight Contractors Pvt Ltd",
            party_gstin="27AAACB1234C1Z5",  # Corporate PAN ('C' 4th char)
            total_amt=Decimal("59000.00"),
            cgst=Decimal("4500.00"),
            sgst=Decimal("4500.00"),
            narration="Contractor civil works 194C",
            entries=[
                {"ledger_name": "Contractor Charges", "amount": "50000.00", "is_debit": True},
                {"ledger_name": "Input CGST", "amount": "4500.00", "is_debit": True},
                {"ledger_name": "Input SGST", "amount": "4500.00", "is_debit": True},
                {"ledger_name": "TDS Payable 194C", "amount": "1000.00", "is_debit": False},
                {
                    "ledger_name": "BuildRight Contractors Pvt Ltd",
                    "amount": "58000.00",
                    "is_debit": False,
                },
            ],
        )

        # B. 194J-PROF v1 (10% valid Oct 2026): 40,000 bill with NO TDS -> MISSING_TDS!
        seed_voucher(
            ext_ref="TALLY-PUR-OCT-2",
            inv_num="PUR-102",
            vtype=TallyVoucherType.PURCHASE,
            vdate=date(2026, 10, 12),
            party="Apex Legal Advisory LLP",
            total_amt=Decimal("40000.00"),
            narration="Legal consultancy services bill",
            entries=[
                {
                    "ledger_name": "Professional Consultancy Fees",
                    "amount": "40000.00",
                    "is_debit": True,
                },
                {"ledger_name": "Apex Legal Advisory LLP", "amount": "40000.00", "is_debit": False},
            ],
        )

        # C. Duplicate of PUR-101 ("PUR 101" under different Tally ref) -> flagged DUPLICATE
        seed_voucher(
            ext_ref="TALLY-PUR-OCT-1-DUP",
            inv_num="PUR 101",
            vtype=TallyVoucherType.PURCHASE,
            vdate=date(2026, 10, 14),
            party="BuildRight Contractors Pvt Ltd",
            total_amt=Decimal("50000.00"),
            narration="Duplicate entry of civil contractor bill",
            entries=[
                {"ledger_name": "Contractor Charges", "amount": "50000.00", "is_debit": True},
                {"ledger_name": "TDS Payable 194C", "amount": "1000.00", "is_debit": False},
                {
                    "ledger_name": "BuildRight Contractors Pvt Ltd",
                    "amount": "49000.00",
                    "is_debit": False,
                },
            ],
        )

        # D. 194C-IND (1%): Individual below 30k single & 100k annual -> NOT APPLICABLE (0 TDS)
        #    Post 24k in Oct 2026 (cum 24k <= 100k) and Dec 2026 bills crossing 100k!
        seed_voucher(
            ext_ref="TALLY-PUR-OCT-3",
            inv_num="SUB-201",
            vtype=TallyVoucherType.PURCHASE,
            vdate=date(2026, 10, 20),
            party="Ramesh Sharma Proprietor",
            party_gstin="27ABCPD1234P1Z2",  # 4th PAN char 'P' = Individual
            total_amt=Decimal("24000.00"),
            narration="Contractor labour job PAN ABCPD1234P",
            entries=[
                {"ledger_name": "Contractor Labour", "amount": "24000.00", "is_debit": True},
                {
                    "ledger_name": "Ramesh Sharma Proprietor",
                    "amount": "24000.00",
                    "is_debit": False,
                },
            ],
        )

        # --- MONTH 2: DECEMBER 2026 (Statutory Due Date = 2027-01-07) ---
        # Cumulative FY test for Ramesh Sharma under 194C-IND (1%):
        # Oct: 24k. Add 25k + 28k (cum 77k <= 100k) -> below; 4th bill 28k (cum 105k > 100k) -> 1%
        for idx, (day_num, amt_val, has_tds) in enumerate(
            [(2, "25000.00", False), (10, "28000.00", False), (22, "28000.00", True)],
            start=2,
        ):
            entries_list: list[dict[str, Any]] = [
                {"ledger_name": "Contractor Labour", "amount": amt_val, "is_debit": True}
            ]
            if has_tds:
                entries_list.append(
                    {"ledger_name": "TDS Payable 194C", "amount": "280.00", "is_debit": False}
                )
                net = f"{Decimal(amt_val) - Decimal('280.00'):.2f}"
                entries_list.append(
                    {"ledger_name": "Ramesh Sharma Proprietor", "amount": net, "is_debit": False}
                )
            else:
                entries_list.append(
                    {
                        "ledger_name": "Ramesh Sharma Proprietor",
                        "amount": amt_val,
                        "is_debit": False,
                    }
                )
            seed_voucher(
                ext_ref=f"TALLY-PUR-DEC-SUB-{idx}",
                inv_num=f"SUB-20{idx}",
                vtype=TallyVoucherType.PURCHASE,
                vdate=date(2026, 12, day_num),
                party="Ramesh Sharma Proprietor",
                party_gstin="27ABCPD1234P1Z2",
                total_amt=Decimal(amt_val),
                narration="Contractor labour job",
                entries=entries_list,
            )

        # --- MONTH 3: MARCH 2027 (Statutory Due Date = 2027-04-30 + Versioned Rule v2 @ 12%!) ---
        # Also test 194I Rent (250,000 -> 10% = 25,000) and 194J-PROF v2 (50,000 -> 12% = 6,000)
        seed_voucher(
            ext_ref="TALLY-PUR-MAR-1",
            inv_num="PROF-MAR-01",
            vtype=TallyVoucherType.PURCHASE,
            vdate=date(2027, 3, 15),
            party="Apex Legal Advisory LLP",
            total_amt=Decimal("50000.00"),
            narration="Q4 legal consultancy professional retainer",
            entries=[
                {
                    "ledger_name": "Professional Consultancy Fees",
                    "amount": "50000.00",
                    "is_debit": True,
                },
                {"ledger_name": "TDS Payable 194J", "amount": "6000.00", "is_debit": False},
                {"ledger_name": "Apex Legal Advisory LLP", "amount": "44000.00", "is_debit": False},
            ],
        )
        seed_voucher(
            ext_ref="TALLY-JRN-MAR-2",
            inv_num="RENT-MAR-01",
            vtype=TallyVoucherType.JOURNAL,
            vdate=date(2027, 3, 25),
            party="Metro Commercial Spaces Ltd",
            total_amt=Decimal("250000.00"),
            narration="Annual office lease rent accrual",
            entries=[
                {"ledger_name": "Office Rent Expense", "amount": "250000.00", "is_debit": True},
                {"ledger_name": "TDS Payable 194I", "amount": "25000.00", "is_debit": False},
                {
                    "ledger_name": "Metro Commercial Spaces Ltd",
                    "amount": "225000.00",
                    "is_debit": False,
                },
            ],
        )

        # Run Sync & Evaluate
        sync_res = client.post(
            "/api/v1/tds/sync",
            headers=acct_h,
            json={"refresh_from_tally": False},
        )
        assert sync_res.status_code == 200, sync_res.text
        dash = sync_res.json()

        # Verify Invoice-wise Evaluations
        by_inv = {i["invoice_number"]: i for i in dash["invoices"]}
        assert by_inv["PUR-101"]["matched_section_code"] == "194C"
        assert by_inv["PUR-101"]["applicable_rate_percent"] == "2.0000"
        assert by_inv["PUR-101"]["taxable_base_amount"] == "50000.0000"
        assert by_inv["PUR-101"]["computed_tds_amount"] == "1000.0000"
        assert by_inv["PUR-101"]["tally_deducted_tds_amount"] == "1000.0000"
        assert by_inv["PUR-101"]["deduction_status"] == TdsDeductionStatus.DEDUCTED.value

        # Missing TDS check (194J v1 = 10% on 40,000 -> 4,000 expected, 0 in Tally)
        assert by_inv["PUR-102"]["matched_rule_version"] == 1
        assert by_inv["PUR-102"]["applicable_rate_percent"] == "10.0000"
        assert by_inv["PUR-102"]["computed_tds_amount"] == "4000.0000"
        assert by_inv["PUR-102"]["tally_deducted_tds_amount"] == "0.0000"
        assert by_inv["PUR-102"]["deduction_status"] == TdsDeductionStatus.MISSING_TDS.value

        # Duplicate safeguard check
        assert by_inv["PUR 101"]["is_duplicate"] is True
        assert by_inv["PUR 101"]["deduction_status"] == TdsDeductionStatus.DUPLICATE.value
        assert by_inv["PUR 101"]["computed_tds_amount"] == "0.0000"

        # Threshold checks (194C-IND: 24k/25k/28k -> 0; 4th bill crossing 100k -> 1% of 28k = 280)
        assert by_inv["SUB-201"]["deduction_status"] == TdsDeductionStatus.NOT_APPLICABLE.value
        assert by_inv["SUB-202"]["computed_tds_amount"] == "0.0000"
        assert by_inv["SUB-203"]["computed_tds_amount"] == "0.0000"
        assert by_inv["SUB-204"]["matched_section_code"] == "194C"
        assert by_inv["SUB-204"]["applicable_rate_percent"] == "1.0000"
        assert by_inv["SUB-204"]["computed_tds_amount"] == "280.0000"
        assert "annual_cumulative_exceeded" in (by_inv["SUB-204"]["threshold_reason"] or "")

        # Versioned Rule v2 check (194J-PROF effective Jan 2027 @ 12%) + 194I Rent @ 10%
        assert by_inv["PROF-MAR-01"]["matched_rule_version"] == 2
        assert by_inv["PROF-MAR-01"]["applicable_rate_percent"] == "12.0000"
        assert by_inv["PROF-MAR-01"]["computed_tds_amount"] == "6000.0000"
        assert by_inv["RENT-MAR-01"]["matched_section_code"] == "194I"
        assert by_inv["RENT-MAR-01"]["computed_tds_amount"] == "25000.0000"

        # Verify Monthly Aggregation & Statutory Due Dates (including March -> April 30 rule!)
        by_month = {m["period_month"]: m for m in dash["monthly_summaries"]}
        assert by_month["2026-10"]["payment_due_date"] == "2026-11-07"
        assert by_month["2026-10"]["duplicate_invoices_count"] == 1
        assert by_month["2026-10"]["invoices_missing_tds"] == 1
        assert (
            by_month["2026-10"]["total_computed_tds"] == "5000.0000"
        )  # 1000 + 4000 (duplicate excluded!)
        assert by_month["2026-10"]["total_tally_deducted_tds"] == "1000.0000"
        assert by_month["2026-12"]["payment_due_date"] == "2027-01-07"
        assert by_month["2026-12"]["total_computed_tds"] == "280.0000"
        assert by_month["2027-03"]["payment_due_date"] == "2027-04-30"
        assert by_month["2027-03"]["total_computed_tds"] == "31000.0000"  # 6000 + 25000

        # 2. Enforce Authorized Accountant Verification & Safeguards
        # Employee & Read-only cannot verify TDS summaries
        assert (
            client.post(
                "/api/v1/tds/monthly/2026-10/verify",
                headers=emp_h,
                json={"approve": True, "acknowledge_missing_tds": True},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/tds/monthly/2026-10/verify",
                headers=ro_h,
                json={"approve": True, "acknowledge_missing_tds": True},
            ).status_code
            == 403
        )

        # Marking paid before verification -> 422
        assert (
            client.post(
                "/api/v1/tds/monthly/2026-10/mark-paid",
                headers=acct_h,
                json={"challan_number": "CH-1", "require_tally_payment_match": False},
            ).status_code
            == 422
        )

        # Verifying Oct 2026 without acknowledging missing TDS invoice -> 422
        assert (
            client.post(
                "/api/v1/tds/monthly/2026-10/verify",
                headers=acct_h,
                json={"approve": True, "acknowledge_missing_tds": False},
            ).status_code
            == 422
        )

        # Accountant acknowledges shortfall & verifies Oct 2026 working
        ver_oct = client.post(
            "/api/v1/tds/monthly/2026-10/verify",
            headers=acct_h,
            json={
                "approve": True,
                "acknowledge_missing_tds": True,
                "notes": "PUR-102 194J shortfall will be paid via self-remittance challan",
            },
        )
        assert ver_oct.status_code == 200
        assert ver_oct.json()["verification_status"] == TdsVerificationStatus.VERIFIED.value

        # Cannot mark paid with require_tally_payment_match=True before Tally Payment voucher exists
        assert (
            client.post(
                "/api/v1/tds/monthly/2026-10/mark-paid",
                headers=acct_h,
                json={"challan_number": "CHLN-OCT-01", "require_tally_payment_match": True},
            ).status_code
            == 422
        )

        # 3. Schedule Reminder, verify dedup, and dispatch once BEFORE payment
        oct_summary_id = by_month["2026-10"]["id"]
        rem1 = client.post(
            "/api/v1/tds/reminders",
            headers=acct_h,
            json={
                "monthly_summary_id": oct_summary_id,
                "channel": "email",
                "recipient": "compliance@tds.example",
                "reminder_kind": "upcoming",
                "scheduled_for": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
            },
        )
        assert rem1.status_code == 201
        # Duplicate reminder prevented
        assert (
            client.post(
                "/api/v1/tds/reminders",
                headers=acct_h,
                json={
                    "monthly_summary_id": oct_summary_id,
                    "channel": "email",
                    "recipient": "compliance@tds.example",
                    "reminder_kind": "upcoming",
                    "scheduled_for": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
                },
            ).status_code
            == 409
        )

        proc1 = client.post("/api/v1/tds/reminders/process", headers=acct_h).json()
        assert proc1["sent_count"] == 1
        assert len(fake_delivery.sent_emails) == 1

        # Schedule a second follow-up reminder (e.g. overdue reminder tomorrow)
        rem2 = client.post(
            "/api/v1/tds/reminders",
            headers=acct_h,
            json={
                "monthly_summary_id": oct_summary_id,
                "channel": "email",
                "recipient": "compliance@tds.example",
                "reminder_kind": "overdue",
                "scheduled_for": (datetime.now(UTC) - timedelta(minutes=5)).isoformat(),
            },
        )
        assert rem2.status_code == 201

        # 4. Record TDS Challan Payment Voucher in Tally for Oct 2026 (5,000 total TDS remitted)
        seed_voucher(
            ext_ref="TALLY-PAY-TDS-OCT-2026",
            inv_num="CHLN-281-OCT",
            vtype=TallyVoucherType.PAYMENT,
            vdate=date(2026, 11, 5),
            party="Income Tax TDS Challan 281",
            total_amt=Decimal("5000.00"),
            narration="TDS remittance for period 2026-10 (194C 1000 + 194J 4000)",
            entries=[
                {"ledger_name": "TDS Payable 194C", "amount": "1000.00", "is_debit": True},
                {"ledger_name": "TDS Payable 194J", "amount": "4000.00", "is_debit": True},
                {"ledger_name": "HDFC Bank", "amount": "5000.00", "is_debit": False},
            ],
        )

        # Check Tally payment & auto-stop scheduled reminder #2
        chk_pay = client.post("/api/v1/tds/monthly/2026-10/check-tally-payment", headers=acct_h)
        assert chk_pay.status_code == 200
        assert chk_pay.json()["payment_recorded_in_tally"] is True
        assert chk_pay.json()["total_paid_tds"] == "5000.0000"
        assert chk_pay.json()["payment_status"] == TdsPaymentStatus.PAID.value

        # Confirm formal Challan / BSR & verify reminder #2 was auto-stopped without sending!
        mark_paid = client.post(
            "/api/v1/tds/monthly/2026-10/mark-paid",
            headers=acct_h,
            json={
                "challan_number": "CHLN-281-OCT",
                "bsr_code": "0510002",
                "require_tally_payment_match": True,
            },
        )
        assert mark_paid.status_code == 200
        assert mark_paid.json()["challan_number"] == "CHLN-281-OCT"
        assert mark_paid.json()["bsr_code"] == "0510002"

        proc2 = client.post("/api/v1/tds/reminders/process", headers=acct_h).json()
        assert proc2["sent_count"] == 0
        assert proc2["stopped_paid_count"] >= 1
        assert len(fake_delivery.sent_emails) == 1  # Still only 1 email sent!
        final_rems = {
            r["id"]: r
            for r in client.get("/api/v1/tds/dashboard", headers=acct_h).json()["reminders"]
        }
        assert final_rems[rem2.json()["id"]]["status"] == TdsReminderStatus.CANCELLED_PAID.value

        # 5. Export PDF and Excel TDS Working Reports
        xlsx_res = client.get(
            "/api/v1/tds/reports/export?period_month=2026-10&format=xlsx",
            headers=acct_h,
        )
        assert xlsx_res.status_code == 200
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_res.content))
        assert "TDS Monthly Working" in wb.sheetnames
        assert "Invoice TDS Summary" in wb.sheetnames
        inv_sheet_text = "\n".join(
            " ".join(str(c or "") for c in row)
            for row in wb["Invoice TDS Summary"].iter_rows(values_only=True)
        )
        assert "PUR-101" in inv_sheet_text
        assert "PUR-102" in inv_sheet_text
        wb.close()

        pdf_res = client.get(
            "/api/v1/tds/reports/export?period_month=2026-10&format=pdf",
            headers=acct_h,
        )
        assert pdf_res.status_code == 200
        assert pdf_res.content.startswith(b"%PDF")
        pdf_doc = fitz.open(stream=pdf_res.content, filetype="pdf")
        pdf_text = "\n".join(page.get_text() for page in pdf_doc)
        pdf_doc.close()
        assert "2026-10" in pdf_text
        assert "PUR-102" in pdf_text
        assert "missing_tds" in pdf_text

        # 6. Multi-tenant isolation: separate org sees zero records from Org A
        other = _register_verify_login(client, full_name="Other Owner", email="other@tds.example")
        other_h = {"Authorization": f"Bearer {other['access_token']}"}
        other_org_id = client.post(
            "/api/v1/organizations", headers=other_h, json={"name": "Isolated Org B"}
        ).json()["id"]
        other_org_h = {**other_h, "X-Organization-ID": other_org_id}
        assert client.get("/api/v1/tds/dashboard", headers=other_org_h).json()["total_entries"] == 0
        assert (
            client.post(
                "/api/v1/tds/monthly/2026-10/verify",
                headers=other_org_h,
                json={"approve": True},
            ).status_code
            == 404
        )
