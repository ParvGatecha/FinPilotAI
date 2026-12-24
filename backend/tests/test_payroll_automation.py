"""End-to-end tests for Payroll Automation: employees, revisions, attendance, statutory, & Tally."""

from __future__ import annotations

import io
import sys
import uuid
from collections.abc import Generator
from datetime import date
from decimal import Decimal
from pathlib import Path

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
from app.modules.integrations.models import TallyCommandType, TallyMasterRecord  # noqa: E402
from app.modules.payroll.adapters import BiometricPunchRecord  # noqa: E402
from app.modules.payroll.models import (  # noqa: E402
    AttendanceStatus,
    KycVerificationStatus,
    LeaveRequestStatus,
    PayrollRunStatus,
)
from app.modules.payroll.router import (  # noqa: E402
    get_biometric_adapter,
    get_payroll_delivery_client,
)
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


class FakeBiometricAdapter:
    """Configurable test biometric device adapter."""

    def __init__(self) -> None:
        self.punches: list[BiometricPunchRecord] = []

    def fetch_daily_attendance(
        self,
        *,
        organization_id: uuid.UUID,
        from_date: date,
        to_date: date,
    ) -> list[BiometricPunchRecord]:
        return [p for p in self.punches if from_date <= p.attendance_date <= to_date]


@pytest.fixture()
def payroll_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[
    tuple[
        TestClient,
        sessionmaker[Session],
        FakeBiometricAdapter,
        FakeReminderDeliveryClient,
        Path,
    ],
    None,
    None,
]:
    db_file = tmp_path / "payroll.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)

    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon-key-test")
    monkeypatch.setenv("SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
    get_settings.cache_clear()

    gotrue = InMemoryGoTrueTransport()
    fake_bio = FakeBiometricAdapter()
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
    app.dependency_overrides[get_biometric_adapter] = lambda: fake_bio
    app.dependency_overrides[get_payroll_delivery_client] = lambda: fake_delivery
    app.dependency_overrides[get_settings] = lambda: test_settings

    with TestClient(app) as client:
        yield client, session_local, fake_bio, fake_delivery, tmp_path

    app.dependency_overrides.clear()
    get_settings.cache_clear()
    engine.dispose()


def _invite(
    client: TestClient, *, owner_h: dict[str, str], email: str, role: str, name: str
) -> dict[str, str]:
    inv = client.post(
        "/api/v1/users/invitations",
        headers=owner_h,
        json={"email": email, "role": role},
    ).json()
    tok = _register_verify_login(client, full_name=name, email=email)
    user_h = {"Authorization": f"Bearer {tok['access_token']}"}
    assert (
        client.post(
            "/api/v1/users/invitations/accept",
            headers=user_h,
            json={"token": inv["invite_token"]},
        ).status_code
        == 200
    )
    return {**user_h, "X-Organization-ID": owner_h["X-Organization-ID"]}


def _bootstrap_payroll(
    client: TestClient,
    session_local: sessionmaker[Session],
    tmp_path: Path,
    tally_url: str,
) -> tuple[dict[str, dict[str, str]], str, str, TallyAgentRunner]:
    owner_t = _register_verify_login(client, full_name="Owner", email="owner@payroll.example")
    owner_h = {"Authorization": f"Bearer {owner_t['access_token']}"}
    org_id = client.post(
        "/api/v1/organizations", headers=owner_h, json={"name": "PeopleOps Corp"}
    ).json()["id"]
    org_h = {**owner_h, "X-Organization-ID": org_id}

    acct_h = _invite(
        client, owner_h=org_h, email="acct@payroll.example", role="accountant", name="HR Payroll"
    )
    rev_h = _invite(
        client, owner_h=org_h, email="rev@payroll.example", role="reviewer", name="Reviewer"
    )
    chk_h = _invite(
        client, owner_h=org_h, email="chk@payroll.example", role="checker", name="Checker"
    )

    reg = client.post(
        "/api/v1/integrations/tally/connections",
        headers=org_h,
        json={"name": "Payroll Tally Bridge"},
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
        execution_log_path=tmp_path / "payroll_agent.jsonl",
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

    # Seed statutory payroll COA ledgers in TallyMasterRecord so Salary Journal validates cleanly
    with session_local() as db:
        for lname in (
            "Salary Expense",
            "Salary Payable",
            "PF Payable",
            "ESI Payable",
            "Professional Tax Payable",
        ):
            db.add(
                TallyMasterRecord(
                    organization_id=uuid.UUID(org_id),
                    connection_id=uuid.UUID(conn_id),
                    master_type="ledger",
                    name=lname,
                    parent_name="Indirect Expenses"
                    if "Expense" in lname
                    else "Current Liabilities",
                )
            )
        db.commit()

    return (
        {"owner": org_h, "accountant": acct_h, "reviewer": rev_h, "checker": chk_h},
        org_id,
        conn_id,
        runner,
    )


def test_complete_payroll_lifecycle_attendance_statutory_revisions_payslips_and_tally(
    payroll_env: tuple[
        TestClient,
        sessionmaker[Session],
        FakeBiometricAdapter,
        FakeReminderDeliveryClient,
        Path,
    ],
) -> None:
    client, session_local, fake_bio, fake_delivery, tmp_path = payroll_env
    state = MockTallyState()

    with MockTallyServer(state) as server:
        users, _, _, runner = _bootstrap_payroll(client, session_local, tmp_path, server.url)
        owner_h = users["owner"]
        acct_h = users["accountant"]
        rev_h = users["reviewer"]
        chk_h = users["checker"]

        # Enable email & WhatsApp notifications
        for ch_payload in (
            {"channel_type": "email", "is_enabled": True, "inbox_address": "hr@peopleops.example"},
            {
                "channel_type": "whatsapp_business",
                "is_enabled": True,
                "whatsapp_phone_number_id": "wa-hr-01",
            },
        ):
            assert (
                client.put(
                    "/api/v1/accounting/automation/channels",
                    headers=owner_h,
                    json=ch_payload,
                ).status_code
                == 200
            )

        # 1. Existing Employee (EMP-01: 18k gross <= 21k ESI ceiling, 2 paid leave bal)
        e1_res = client.post(
            "/api/v1/payroll/employees",
            headers=acct_h,
            json={
                "employee_code": "EMP-01",
                "full_name": "Asha Kulkarni",
                "email": "asha@peopleops.example",
                "phone": "+919800000001",
                "department": "Operations",
                "joining_date": "2025-04-01",
                "bank_name": "HDFC Bank",
                "bank_account_number": "123400009999",
                "bank_ifsc": "HDFC0000123",
                "pf_enabled": True,
                "pf_restrict_to_ceiling": True,
                "esi_enabled": True,
                "pt_enabled": True,
                "pt_state": "Maharashtra",
                "paid_leave_balance": 2.0,
                "basic_salary": 12000,
                "hra_amount": 4000,
                "special_allowance": 2000,
            },
        )
        assert e1_res.status_code == 201, e1_res.text
        e1 = e1_res.json()
        assert e1["kyc_status"] == KycVerificationStatus.NOT_INITIATED.value

        # Verify DigiLocker KYC NEVER simulates verification without authorized provider
        kyc_res = client.post(
            f"/api/v1/payroll/employees/{e1['id']}/kyc/digilocker/initiate",
            headers=acct_h,
            json={"redirect_uri": "https://app.finpilot.example/payroll"},
        )
        assert kyc_res.status_code == 422
        assert kyc_res.json()["code"] == "DIGILOCKER_NOT_CONFIGURED"

        # 2. Second Employee (EMP-02: 45k gross > 21k ESI ceiling, PF capped at 15k)
        #    Joins mid-month on 2026-10-17 -> 15/31 days in Oct 2026 (New Employee!)
        e2_res = client.post(
            "/api/v1/payroll/employees",
            headers=acct_h,
            json={
                "employee_code": "EMP-02",
                "full_name": "Vikram Mehta",
                "email": "vikram@peopleops.example",
                "phone": "+919800000002",
                "department": "Engineering",
                "joining_date": "2026-10-17",
                "pf_enabled": True,
                "pf_restrict_to_ceiling": True,
                "pf_wage_ceiling": 15000,
                "esi_enabled": True,
                "esi_gross_ceiling": 21000,
                "pt_enabled": True,
                "pt_state": "Maharashtra",
                "basic_salary": 31000,
                "hra_amount": 9000,
                "special_allowance": 5000,
            },
        )
        assert e2_res.status_code == 201, e2_res.text
        e2_res.json()

        # 3. Salary Revision for EMP-01 from 2026-10-01 (18k -> 20k gross, <= 21k ESI)
        rev_res = client.post(
            f"/api/v1/payroll/employees/{e1['id']}/salary-revision",
            headers=acct_h,
            json={
                "effective_from": "2026-10-01",
                "basic_salary": 14000,
                "hra_amount": 4000,
                "special_allowance": 2000,
                "reason": "Annual appraisal increment",
            },
        )
        assert rev_res.status_code == 201

        # Sep 2026 payroll ONLY includes Existing Employee EMP-01 at pre-revision 18,000!
        sep_run = client.post(
            "/api/v1/payroll/runs",
            headers=acct_h,
            json={"pay_period": "2026-09", "submit_for_approval": False},
        )
        assert sep_run.status_code == 201, sep_run.text
        assert sep_run.json()["total_employees"] == 1
        assert sep_run.json()["total_gross_salary"] == "18000.0000"

        # 4. Attendance Imports (CSV, Excel, Biometric) + HR Correction + Leave Deduction
        # CSV marks EMP-01 absent on 2026-10-05; HR manual correction flips it to present!
        csv_bytes = (
            b"employee_code,attendance_date,status,hours_worked,remarks\n"
            b"EMP-01,2026-10-05,absent,0,Biometric miss\n"
        )
        assert (
            client.post(
                "/api/v1/payroll/attendance/import",
                headers=acct_h,
                files={"file": ("oct_att.csv", csv_bytes, "text/csv")},
            ).status_code
            == 201
        )

        # Excel (.xlsx) import marks EMP-02 present on 2026-10-17
        wb = openpyxl.Workbook()
        ws = wb.active
        assert ws is not None
        ws.append(["employee_code", "attendance_date", "status", "hours_worked"])
        ws.append(["EMP-02", "2026-10-17", "present", 8])
        xlsx_buf = io.BytesIO()
        wb.save(xlsx_buf)
        wb.close()
        assert (
            client.post(
                "/api/v1/payroll/attendance/import",
                headers=acct_h,
                files={
                    "file": (
                        "oct_att.xlsx",
                        xlsx_buf.getvalue(),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
            ).status_code
            == 201
        )

        # Biometric adapter sync
        fake_bio.punches.append(
            BiometricPunchRecord(
                employee_code="EMP-01",
                attendance_date=date(2026, 10, 6),
                status=AttendanceStatus.PRESENT,
                hours_worked=Decimal("8.5"),
            )
        )
        bio_res = client.post(
            "/api/v1/payroll/attendance/biometric/sync?from_date=2026-10-01&to_date=2026-10-31",
            headers=acct_h,
        )
        assert bio_res.status_code == 200
        assert len(bio_res.json()) == 1

        # Manual HR Correction fixes EMP-01 2026-10-05 absent -> present!
        corr_res = client.post(
            "/api/v1/payroll/attendance/correct",
            headers=acct_h,
            json={
                "employee_id": e1["id"],
                "attendance_date": "2026-10-05",
                "status": "present",
                "hours_worked": 8.0,
                "remarks": "Verified with manager sign-in sheet",
            },
        )
        assert corr_res.status_code == 200
        assert corr_res.json()["is_manual_correction"] is True

        # Leave Management: EMP-01 has 2.0 paid leave balance, requests 3 days (Oct 12..14)
        # Approval consumes 2 paid leaves + converts 1 day to unpaid leave (LOP)!
        lv = client.post(
            "/api/v1/payroll/leaves",
            headers=acct_h,
            json={
                "employee_id": e1["id"],
                "start_date": "2026-10-12",
                "end_date": "2026-10-14",
                "leave_type": "paid_leave",
                "reason": "Family travel",
            },
        )
        assert lv.status_code == 201
        dec = client.post(
            f"/api/v1/payroll/leaves/{lv.json()['id']}/decision",
            headers=acct_h,
            json={"approve": True},
        )
        assert dec.status_code == 200
        assert dec.json()["status"] == LeaveRequestStatus.APPROVED.value

        # 5. Execute October 2026 Monthly Payroll Calculation & Approval Submission
        oct_res = client.post(
            "/api/v1/payroll/runs",
            headers=acct_h,
            json={"pay_period": "2026-10", "submit_for_approval": True},
        )
        assert oct_res.status_code == 201, oct_res.text
        run = oct_res.json()
        run_id = run["id"]
        assert run["status"] == PayrollRunStatus.PENDING_REVIEWER.value
        assert run["tally_voucher_id"] is not None

        slips = {s["employee_code"]: s for s in run["payslips"]}
        # Check EMP-01 (Existing + Revised 20k + 30/31 payable days due to 1 unpaid leave day):
        s1 = slips["EMP-01"]
        assert s1["paid_leave_days"] == "2.00"
        assert s1["unpaid_leave_days"] == "1.00"
        assert s1["payable_days"] == "30.00"
        # Gross ~19,354.84; Basic ~13,548.39 -> PF 1625.81; ESI 145.16; PT 200
        assert Decimal(s1["gross_salary"]) > Decimal("19350")
        assert Decimal(s1["pf_employee"]) > Decimal("1620")
        assert Decimal(s1["esi_employee"]) > Decimal("140")
        assert s1["professional_tax"] == "200.0000"

        # Check EMP-02 (New Employee joined Oct 17 -> 15/31 days; High pay -> ESI=0, PF cap 15k)
        s2 = slips["EMP-02"]
        assert s2["payable_days"] == "15.00"
        assert s2["esi_employee"] == "0.0000"
        assert Decimal(s2["pf_employee"]) == Decimal(
            "1800.0000"
        )  # min(15000 basic_earned, 15000 ceiling) * 12%
        assert s2["professional_tax"] == "200.0000"

        # Cannot notify payslips or post before approval!
        assert (
            client.post(
                f"/api/v1/payroll/runs/{run_id}/notify-payslips",
                headers=acct_h,
                json={"channel": "email"},
            ).status_code
            == 422
        )

        # 6. Reviewer & Checker Approval + Tally Salary Voucher Posting
        assert (
            client.post(
                f"/api/v1/payroll/runs/{run_id}/reviewer-approve",
                headers=rev_h,
                json={"comment": "Verified leaves & PF/ESI"},
            ).status_code
            == 200
        )
        # Self-approval prevented!
        assert (
            client.post(
                f"/api/v1/payroll/runs/{run_id}/checker-approve",
                headers={**rev_h, "Idempotency-Key": "pay-self-01"},
                json={},
            ).status_code
            == 403
        )
        chk_res = client.post(
            f"/api/v1/payroll/runs/{run_id}/checker-approve",
            headers={**chk_h, "Idempotency-Key": "pay-chk-01"},
            json={"comment": "Approved for salary voucher posting"},
        )
        assert chk_res.status_code == 200, chk_res.text

        # Local Windows agent posts Salary Journal Voucher to MockTallyServer!
        runner.run_once()
        assert any(v["voucher_type"] == "Journal" for v in state.imported_vouchers)

        final_dash = client.get("/api/v1/payroll/dashboard", headers=acct_h).json()
        oct_final = next(r for r in final_dash["runs"] if r["id"] == run_id)
        assert oct_final["status"] == PayrollRunStatus.POSTED.value

        # 7. Payslip PDF, Accounting Excel/PDF Reports, & Email/WhatsApp Notifications
        slip_pdf = client.get(f"/api/v1/payroll/payslips/{s1['id']}/pdf", headers=acct_h)
        assert slip_pdf.status_code == 200
        assert slip_pdf.content.startswith(b"%PDF")
        pdf_doc = fitz.open(stream=slip_pdf.content, filetype="pdf")
        assert "Asha Kulkarni" in "\n".join(
            pdf_doc[i].get_text() for i in range(pdf_doc.page_count)
        )
        pdf_doc.close()

        rpt_xlsx = client.get(f"/api/v1/payroll/runs/{run_id}/export?format=xlsx", headers=acct_h)
        assert rpt_xlsx.status_code == 200
        wb_out = openpyxl.load_workbook(io.BytesIO(rpt_xlsx.content))
        assert {"Payroll Summary", "Salary Voucher"} <= set(wb_out.sheetnames)
        wb_out.close()

        rpt_pdf = client.get(f"/api/v1/payroll/runs/{run_id}/export?format=pdf", headers=acct_h)
        assert rpt_pdf.status_code == 200 and rpt_pdf.content.startswith(b"%PDF")

        assert (
            client.post(
                f"/api/v1/payroll/runs/{run_id}/notify-payslips",
                headers=acct_h,
                json={"channel": "email"},
            ).json()["notified_count"]
            == 2
        )
        assert (
            client.post(
                f"/api/v1/payroll/runs/{run_id}/notify-payslips",
                headers=acct_h,
                json={"channel": "whatsapp_business"},
            ).json()["notified_count"]
            == 2
        )
        assert len(fake_delivery.sent_emails) == 2
        assert len(fake_delivery.sent_whatsapp) == 2


def test_us_demo_seed_editable_components_taxes_pdf_and_time_tracker(
    payroll_env: tuple[
        TestClient,
        sessionmaker[Session],
        FakeBiometricAdapter,
        FakeReminderDeliveryClient,
        Path,
    ],
) -> None:
    client, session_local, _, _, tmp_path = payroll_env
    state = MockTallyState()

    with MockTallyServer(state) as server:
        roles, _, _, _ = _bootstrap_payroll(client, session_local, tmp_path, server.url)
        acct_h = roles["accountant"]

        # 1. Seed full US Demo Dataset
        seed_res = client.post("/api/v1/payroll/demo-seed?pay_period=2026-12", headers=acct_h)
        assert seed_res.status_code == 200, seed_res.text
        seed = seed_res.json()
        assert seed["employees_created"] == 6
        assert seed["attendance_records_seeded"] == 18
        assert seed["leave_requests_seeded"] == 2

        dash = client.get("/api/v1/payroll/dashboard", headers=acct_h).json()
        assert dash["employees_count"] == 6
        assert len(dash["runs"]) == 1
        assert len(dash["attendance_records"]) >= 18
        assert dash["time_tracker_config"]["provider"] == "clockify"

        run = dash["runs"][0]
        sarah = next(e for e in dash["employees"] if e["employee_code"] == "US-101")
        sarah_slip = next(s for s in run["payslips"] if s["employee_code"] == "US-101")

        # 2. Edit employee salary components & income tax % directly
        patch_emp = client.patch(
            f"/api/v1/payroll/employees/{sarah['id']}",
            headers=acct_h,
            json={
                "basic_salary": 9200.00,
                "other_allowances": 800.00,
                "tax_rate_percent": 16.5,
                "pf_employee_rate_percent": 7.5,
                "pt_monthly_override": 250.00,
                "work_mode": "hybrid",
            },
        )
        assert patch_emp.status_code == 200, patch_emp.text
        emp_updated = patch_emp.json()
        assert Decimal(emp_updated["basic_salary"]) == Decimal("9200.0000")
        assert Decimal(emp_updated["tax_rate_percent"]) == Decimal("16.500")
        assert Decimal(emp_updated["pt_monthly_override"]) == Decimal("250.0000")
        assert emp_updated["work_mode"] == "hybrid"

        # 3. Edit individual payslip components & taxes -> run totals & voucher preview update
        old_run_net = Decimal(run["total_net_salary"])
        old_slip_net = Decimal(sarah_slip["net_salary"])
        patch_slip = client.patch(
            f"/api/v1/payroll/payslips/{sarah_slip['id']}",
            headers=acct_h,
            json={
                "basic_earned": 9000.00,
                "hra_earned": 600.00,
                "special_allowance_earned": 400.00,
                "other_allowances_earned": 500.00,
                "pf_employee": 600.00,
                "esi_employee": 100.00,
                "professional_tax": 300.00,
                "other_deductions": 1500.00,
                "override_reason": "Spot bonus & federal withholding adjustment",
            },
        )
        assert patch_slip.status_code == 200, patch_slip.text
        updated_run = patch_slip.json()
        updated_slip = next(s for s in updated_run["payslips"] if s["id"] == sarah_slip["id"])
        assert Decimal(updated_slip["gross_salary"]) == Decimal("10500.0000")
        assert Decimal(updated_slip["total_deductions"]) == Decimal("2500.0000")
        assert Decimal(updated_slip["net_salary"]) == Decimal("8000.0000")
        assert updated_slip["calculation_notes"]["manual_override"] is True
        assert Decimal(updated_run["total_net_salary"]) == old_run_net - old_slip_net + Decimal(
            "8000.0000"
        )

        # 4. Sample CSV & PDF timesheet downloads + PDF attendance import with WFH/WFO modes
        sample_pdf = client.get("/api/v1/payroll/attendance/sample?format=pdf", headers=acct_h)
        assert sample_pdf.status_code == 200
        assert sample_pdf.content.startswith(b"%PDF")

        pdf_up = client.post(
            "/api/v1/payroll/attendance/import",
            headers=acct_h,
            files={"file": ("wfh_timesheet.pdf", sample_pdf.content, "application/pdf")},
        )
        assert pdf_up.status_code == 201, pdf_up.text
        assert len(pdf_up.json()) >= 1
        assert all(row["source"] == "pdf_import" for row in pdf_up.json())

        # 5. Time-tracking software config, live pull sync, & webhook WFH/WFO intake
        cfg_res = client.put(
            "/api/v1/payroll/time-tracker/config",
            headers=acct_h,
            json={
                "provider": "toggl",
                "is_enabled": True,
                "workspace_id": "us-toggl-ws",
                "webhook_secret": "tracker-sec-123",
                "default_wfh_tag": "remote",
            },
        )
        assert cfg_res.status_code == 200
        assert cfg_res.json()["provider"] == "toggl"

        sync_res = client.post(
            "/api/v1/payroll/time-tracker/sync",
            headers=acct_h,
            json={"to_date": "2026-12-10"},
        )
        assert sync_res.status_code == 200, sync_res.text
        assert len(sync_res.json()) == 6
        assert any(r["work_mode"] == "wfh" for r in sync_res.json())
        assert any(r["work_mode"] == "wfo" for r in sync_res.json())

        wh_res = client.post(
            "/api/v1/payroll/time-tracker/webhook",
            headers={**acct_h, "X-Timetracker-Secret": "tracker-sec-123"},
            json={
                "provider": "clockify",
                "entries": [
                    {
                        "employee_code": "US-101",
                        "attendance_date": "2026-12-11",
                        "hours_worked": 9.5,
                        "work_mode": "wfh",
                        "remarks": "Sprint release support (WFH)",
                    }
                ],
            },
        )
        assert wh_res.status_code == 200, wh_res.text
        assert wh_res.json()[0]["work_mode"] == "wfh"
        assert Decimal(wh_res.json()[0]["hours_worked"]) == Decimal("9.50")

        # 6. Download Sample Employee & Attendance Excel (.xlsx) and Bulk Upload Employees
        emp_sample = client.get("/api/v1/payroll/employees/sample?format=xlsx", headers=acct_h)
        assert emp_sample.status_code == 200
        emp_up = client.post(
            "/api/v1/payroll/employees/import",
            headers=acct_h,
            files={
                "file": (
                    "us_employees_roster.xlsx",
                    emp_sample.content,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert emp_up.status_code == 201, emp_up.text
        imported_emps = emp_up.json()
        assert len(imported_emps) == 4
        assert any(
            e["employee_code"] == "US-201" and Decimal(e["tax_rate_percent"]) == Decimal("16.000")
            for e in imported_emps
        )

        att_xlsx = client.get("/api/v1/payroll/attendance/sample?format=xlsx", headers=acct_h)
        assert att_xlsx.status_code == 200
        att_up = client.post(
            "/api/v1/payroll/attendance/import",
            headers=acct_h,
            files={
                "file": (
                    "sample_timesheet.xlsx",
                    att_xlsx.content,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert att_up.status_code == 201, att_up.text
        assert len(att_up.json()) >= 4

        # 7. Verify seeded & Excel-imported payroll employees appear in Team (/users/members)
        team_res = client.get("/api/v1/users/members", headers=acct_h)
        assert team_res.status_code == 200, team_res.text
        team_emails = {m["email"] for m in team_res.json()}
        assert "sarah.jenkins@usclient-demo.com" in team_emails
        assert "claire.bennett@usclient-demo.com" in team_emails
        assert any(
            m["email"] == "sarah.jenkins@usclient-demo.com" and m["role"] == "employee"
            for m in team_res.json()
        )

        # 8. Test real Frontier Payroll PDF sample preset + direct PDF packet upload
        fr_seed = client.post("/api/v1/payroll/demo-seed?preset=frontier", headers=acct_h)
        assert fr_seed.status_code == 200, fr_seed.text
        assert fr_seed.json()["employees_created"] == 9
        assert fr_seed.json()["pay_period"] == "2026-01"

        nd_pdf = (
            Path(__file__).resolve().parents[2]
            / "sample_test_pdfs"
            / "Frontier Payroll Reports 2026"
            / "North Dakota Fitness (Verge)"
            / "2026-02-06 North Dakota Fitness Billing Packet.pdf"
        )
        nd_res = client.post(
            "/api/v1/payroll/import-packet-pdf",
            headers=acct_h,
            files={"file": (nd_pdf.name, nd_pdf.read_bytes(), "application/pdf")},
        )
        assert nd_res.status_code == 201, nd_res.text
        assert nd_res.json()["employees_created"] == 20
        dash_after_pdf = client.get("/api/v1/payroll/dashboard", headers=acct_h).json()
        codes = {e["employee_code"] for e in dash_after_pdf["employees"]}
        assert "MOOS0326" in codes
        assert "GLD8610" in codes
