"""Comprehensive synthetic GST & Tally reconciliation tests across all 6 checks."""

from __future__ import annotations

import io
import sys
import uuid
from collections.abc import Generator
from datetime import date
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
from app.modules.gst.models import (  # noqa: E402
    GstCheckCategory,
    GstDatasetSource,
    GstDiscrepancyType,
    GstItcStatus,
    GstNoticeStatus,
    GstReviewStatus,
)
from app.modules.gst.router import get_gst_api_provider  # noqa: E402
from app.modules.integrations.models import (  # noqa: E402
    TallyCommandType,
    TallyVoucher,
    TallyVoucherPostingStatus,
    TallyVoucherType,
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
from tests.test_sales_purchase_automation import _FastApiAppTransport  # noqa: E402


class SyntheticAuthorizedGstApiProvider:
    """Authorized GSP API provider returning GSTR-1 while 2B/3B/EWB test file fallback."""

    def __init__(self, datasets: dict[GstDatasetSource, list[dict[str, Any]]]) -> None:
        self.datasets = datasets

    def fetch_dataset(
        self,
        *,
        source_type: GstDatasetSource,
        return_period: str,
        gstin: str | None,
    ) -> list[dict[str, Any]]:
        return [
            r
            for r in self.datasets.get(source_type, [])
            if str(r.get("return_period", return_period)) == return_period
        ]


@pytest.fixture()
def gst_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[
    tuple[
        TestClient,
        sessionmaker[Session],
        SyntheticAuthorizedGstApiProvider,
        Path,
    ],
    None,
    None,
]:
    db_file = tmp_path / "gst.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)

    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon-key-test")
    monkeypatch.setenv("SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
    get_settings.cache_clear()

    gotrue = InMemoryGoTrueTransport()
    api_provider = SyntheticAuthorizedGstApiProvider({})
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
    app.dependency_overrides[get_gst_api_provider] = lambda: api_provider
    app.dependency_overrides[get_settings] = lambda: test_settings

    with TestClient(app) as client:
        yield client, session_local, api_provider, tmp_path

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
    assert (
        client.post(
            "/api/v1/users/invitations/accept",
            headers=user_h,
            json={"token": inv["invite_token"]},
        ).status_code
        == 200
    )
    return {**user_h, "X-Organization-ID": owner_org_headers["X-Organization-ID"]}


def _bootstrap_gst_org(
    client: TestClient, tmp_path: Path, tally_url: str
) -> tuple[dict[str, dict[str, str]], str, str, TallyAgentRunner]:
    owner_t = _register_verify_login(client, full_name="Owner", email="owner@gst.example")
    owner_h = {"Authorization": f"Bearer {owner_t['access_token']}"}
    org_id = client.post(
        "/api/v1/organizations", headers=owner_h, json={"name": "Indus Manufacturing Pvt Ltd"}
    ).json()["id"]
    org_h = {**owner_h, "X-Organization-ID": org_id}

    client.post(
        "/api/v1/organizations/current/companies",
        headers=org_h,
        json={
            "name": "Indus Plant 1",
            "legal_name": "Indus Manufacturing Pvt Ltd",
            "code": "IND01",
            "tax_id": "27AAACI1234A1Z5",
        },
    )

    acct_h = _invite_and_accept(
        client,
        owner_org_headers=org_h,
        email="acct@gst.example",
        full_name="GST Accountant",
        role="accountant",
    )
    emp_h = _invite_and_accept(
        client,
        owner_org_headers=org_h,
        email="emp@gst.example",
        full_name="Junior Staff",
        role="employee",
    )

    reg = client.post(
        "/api/v1/integrations/tally/connections",
        headers=org_h,
        json={"name": "GST Tally Bridge"},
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
        execution_log_path=tmp_path / "gst_agent.jsonl",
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
    return {"owner": org_h, "accountant": acct_h, "employee": emp_h}, org_id, conn_id, runner


def _make_xlsx_bytes(headers: list[str], rows: list[list[Any]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(headers)
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def test_comprehensive_six_way_gst_reconciliation_with_synthetic_datasets(
    gst_env: tuple[
        TestClient,
        sessionmaker[Session],
        SyntheticAuthorizedGstApiProvider,
        Path,
    ],
) -> None:
    client, session_local, api_provider, tmp_path = gst_env
    state = MockTallyState()

    with MockTallyServer(state) as server:
        users, org_id, conn_id, _ = _bootstrap_gst_org(client, tmp_path, server.url)
        acct_h = users["accountant"]
        emp_h = users["employee"]
        org_uuid = uuid.UUID(org_id)
        conn_uuid = uuid.UUID(conn_id)
        own_gstin = "27AAACI1234A1Z5"

        # 1. Verify Versioned Effective-Dated GST Rules
        rules = client.get("/api/v1/gst/rules", headers=acct_h).json()
        assert {r["rule_code"] for r in rules} >= {
            "GST-TOL-MATCH",
            "GST-ITC-ELIGIBILITY",
            "GST-EWB-CONSISTENCY",
            "GST-NOTICE-SLA",
        }
        v2_tol = client.post(
            "/api/v1/gst/rules",
            headers=acct_h,
            json={
                "rule_code": "GST-TOL-MATCH",
                "rule_category": "tolerance",
                "title": "FY26 Tolerance Policy v2",
                "effective_from": "2026-04-01",
                "parameters": {
                    "taxable_tolerance": "2.00",
                    "tax_tolerance": "2.00",
                    "cross_period_timing_months": 2,
                },
            },
        )
        assert v2_tol.status_code == 201
        assert v2_tol.json()["version"] == 2

        def seed_tally(
            *,
            ext_ref: str,
            inv_no: str,
            vtype: TallyVoucherType,
            vdate: date,
            party: str,
            party_gstin: str | None,
            taxable: Decimal,
            cgst: Decimal = Decimal("0"),
            sgst: Decimal = Decimal("0"),
            igst: Decimal = Decimal("0"),
            ledger: str = "Raw Material Purchases",
            narration: str = "",
        ) -> None:
            total = taxable + cgst + sgst + igst
            with session_local() as db:
                db.add(
                    TallyVoucher(
                        organization_id=org_uuid,
                        connection_id=conn_uuid,
                        direction="inbound",
                        voucher_type=vtype,
                        voucher_number=inv_no,
                        external_reference=ext_ref,
                        voucher_date=vdate,
                        party_ledger_name=party,
                        party_gstin=party_gstin,
                        narration=narration,
                        total_amount=total,
                        cgst_amount=cgst,
                        sgst_amount=sgst,
                        igst_amount=igst,
                        entries=[
                            {"ledger_name": ledger, "amount": f"{taxable:.2f}", "is_debit": True},
                            {"ledger_name": party, "amount": f"{total:.2f}", "is_debit": False},
                        ],
                        posting_status=TallyVoucherPostingStatus.SYNCED,
                    )
                )
                db.commit()

        # --- SYNTHETIC TALLY PURCHASE REGISTER (Period 2026-10) ---
        # P1: Clean exact match -> Eligible ITC (1,800)
        seed_tally(
            ext_ref="TP-1",
            inv_no="SUP-101",
            vtype=TallyVoucherType.PURCHASE,
            vdate=date(2026, 10, 5),
            party="Bharat Steel Traders",
            party_gstin="27AAACB1234A1Z5",
            taxable=Decimal("10000"),
            cgst=Decimal("900"),
            sgst=Decimal("900"),
        )
        # P2: Duplicate in Tally Purchase ("SUP 101") -> duplicate_invoice & 0 ITC
        seed_tally(
            ext_ref="TP-1-DUP",
            inv_no="SUP 101",
            vtype=TallyVoucherType.PURCHASE,
            vdate=date(2026, 10, 6),
            party="Bharat Steel Traders",
            party_gstin="27AAACB1234A1Z5",
            taxable=Decimal("10000"),
            cgst=Decimal("900"),
            sgst=Decimal("900"),
        )
        # P3: Missing in GSTR-2B -> missing_invoice & Deferred ITC u/s 16(2)(aa)
        seed_tally(
            ext_ref="TP-2",
            inv_no="SUP-102",
            vtype=TallyVoucherType.PURCHASE,
            vdate=date(2026, 10, 8),
            party="NoFile Vendor Co",
            party_gstin="27AAACN9999A1Z1",
            taxable=Decimal("20000"),
            cgst=Decimal("1800"),
            sgst=Decimal("1800"),
        )
        # P4: Blocked Credit u/s 17(5) ("Motor Vehicle Car Repair", HSN 8703) EVEN THOUGH MATCHED!
        seed_tally(
            ext_ref="TP-3",
            inv_no="SUP-103",
            vtype=TallyVoucherType.PURCHASE,
            vdate=date(2026, 10, 10),
            party="City Motors Garage",
            party_gstin="27AAACM1111A1Z2",
            taxable=Decimal("15000"),
            cgst=Decimal("1350"),
            sgst=Decimal("1350"),
            ledger="Motor Vehicle Car Repair",
            narration="HSN 8703 service",
        )
        # P5: GSTIN Mismatch + Tax Diff (Tally has CGST+SGST 1800; 2B has diff GSTIN & 1200)
        seed_tally(
            ext_ref="TP-4",
            inv_no="SUP-104",
            vtype=TallyVoucherType.PURCHASE,
            vdate=date(2026, 10, 12),
            party="Apex Tools",
            party_gstin="27AAACA2222A1Z3",
            taxable=Decimal("10000"),
            cgst=Decimal("900"),
            sgst=Decimal("900"),
        )
        # P6: Tax Classification Mismatch (Books IGST 1800 vs 2B CGST+SGST 1800)
        seed_tally(
            ext_ref="TP-5",
            inv_no="SUP-105",
            vtype=TallyVoucherType.PURCHASE,
            vdate=date(2026, 10, 14),
            party="InterState Cables",
            party_gstin="29AAACI3333A1Z4",
            taxable=Decimal("10000"),
            igst=Decimal("1800"),
        )
        # P7: Timing Difference (Books Oct 2026, supplier filed late in GSTR-2B Nov 2026!)
        seed_tally(
            ext_ref="TP-6",
            inv_no="SUP-106",
            vtype=TallyVoucherType.PURCHASE,
            vdate=date(2026, 10, 28),
            party="LateFiler Logistics",
            party_gstin="27AAACL4444A1Z5",
            taxable=Decimal("8000"),
            cgst=Decimal("720"),
            sgst=Decimal("720"),
        )
        # P8: Rule 37 180-day Unpaid Reversal (Matched in 2B, but unpaid_days: 195 -> reversal!)
        seed_tally(
            ext_ref="TP-7",
            inv_no="SUP-107",
            vtype=TallyVoucherType.PURCHASE,
            vdate=date(2026, 10, 18),
            party="Delayed Pay Vendor",
            party_gstin="27AAACD5555A1Z6",
            taxable=Decimal("10000"),
            cgst=Decimal("900"),
            sgst=Decimal("900"),
            narration="unpaid_days: 195",
        )
        # P9: Purchase Credit Note -> requires ITC reversal!
        seed_tally(
            ext_ref="TP-CN-1",
            inv_no="SUP-CN-01",
            vtype=TallyVoucherType.CREDIT_NOTE,
            vdate=date(2026, 10, 25),
            party="Bharat Steel Traders",
            party_gstin="27AAACB1234A1Z5",
            taxable=Decimal("2000"),
            cgst=Decimal("180"),
            sgst=Decimal("180"),
        )

        # --- SYNTHETIC TALLY SALES REGISTER (Period 2026-10) ---
        # S1: High-value goods invoice (Total 118,000 > 50k EWB threshold) -> matches GSTR-1 & EWB
        seed_tally(
            ext_ref="TS-1",
            inv_no="SAL-201",
            vtype=TallyVoucherType.SALES,
            vdate=date(2026, 10, 4),
            party="Alpha Buyers Pvt Ltd",
            party_gstin="27AAACA8888A1Z1",
            taxable=Decimal("100000"),
            cgst=Decimal("9000"),
            sgst=Decimal("9000"),
        )
        # S2: High-value goods invoice missing from GSTR-1 AND missing EWB!
        seed_tally(
            ext_ref="TS-2",
            inv_no="SAL-202",
            vtype=TallyVoucherType.SALES,
            vdate=date(2026, 10, 9),
            party="Beta Retail",
            party_gstin="29AAACB7777A1Z2",
            taxable=Decimal("60000"),
            igst=Decimal("10800"),
        )
        # S3: Outward Credit Note (reduces net sales & GSTR-1 liability by taxable 10k, IGST 1,800)
        seed_tally(
            ext_ref="TS-CN-1",
            inv_no="SAL-CN-01",
            vtype=TallyVoucherType.CREDIT_NOTE,
            vdate=date(2026, 10, 20),
            party="Beta Retail",
            party_gstin="29AAACB7777A1Z2",
            taxable=Decimal("10000"),
            igst=Decimal("1800"),
            ledger="Domestic Sales",
        )

        # 2. Ingest GSTR-1 via Authorized API Provider (plus SAL-203 missing EWB > 50k!)
        api_provider.datasets[GstDatasetSource.GSTR1] = [
            {
                "return_period": "2026-10",
                "invoice_number": "SAL-201",
                "invoice_date": "2026-10-04",
                "party_name": "Alpha Buyers Pvt Ltd",
                "party_gstin": "27AAACA8888A1Z1",
                "own_gstin": own_gstin,
                "taxable_value": 100000,
                "cgst_amount": 9000,
                "sgst_amount": 9000,
                "is_goods_supply": True,
            },
            {
                "return_period": "2026-10",
                "invoice_number": "SAL-203",  # In GSTR-1 missing from Tally AND >50k missing EWB!
                "invoice_date": "2026-10-15",
                "party_name": "Gamma Exports",
                "party_gstin": "29AAACG6666A1Z3",
                "own_gstin": own_gstin,
                "taxable_value": 80000,
                "igst_amount": 14400,
                "is_goods_supply": True,
            },
            {
                "doc_kind": "credit_note",
                "return_period": "2026-10",
                "invoice_number": "SAL-CN-01",
                "invoice_date": "2026-10-20",
                "party_name": "Beta Retail",
                "party_gstin": "29AAACB7777A1Z2",
                "own_gstin": own_gstin,
                "taxable_value": 10000,
                "igst_amount": 1800,
            },
        ]
        api_res = client.post(
            "/api/v1/gst/datasets/api-fetch",
            headers=acct_h,
            json={"return_period": "2026-10", "gstin": own_gstin, "sources": ["gstr1"]},
        )
        assert api_res.status_code == 200
        assert api_res.json()["gstr1"] == 3

        # 3. Upload GSTR-2B via Excel (.xlsx) fallback (including 2026-11 timing entry SUP-106!)
        g2b_xlsx = _make_xlsx_bytes(
            [
                "return_period",
                "doc_kind",
                "invoice_number",
                "invoice_date",
                "party_name",
                "party_gstin",
                "taxable_value",
                "cgst_amount",
                "sgst_amount",
                "igst_amount",
                "itc_available_flag",
            ],
            [
                [
                    "2026-10",
                    "invoice",
                    "SUP-101",
                    "2026-10-05",
                    "Bharat Steel Traders",
                    "27AAACB1234A1Z5",
                    10000,
                    900,
                    900,
                    0,
                    "Y",
                ],
                [
                    "2026-10",
                    "invoice",
                    "SUP-103",
                    "2026-10-10",
                    "City Motors Garage",
                    "27AAACM1111A1Z2",
                    15000,
                    1350,
                    1350,
                    0,
                    "Y",
                ],
                [
                    "2026-10",
                    "invoice",
                    "SUP-104",
                    "2026-10-12",
                    "Apex Tools",
                    "27AAACA9999A1Z9",
                    10000,
                    600,
                    600,
                    0,
                    "Y",
                ],
                [
                    "2026-10",
                    "invoice",
                    "SUP-105",
                    "2026-10-14",
                    "InterState Cables",
                    "29AAACI3333A1Z4",
                    10000,
                    900,
                    900,
                    0,
                    "Y",
                ],
                [
                    "2026-11",
                    "invoice",
                    "SUP-106",
                    "2026-10-28",
                    "LateFiler Logistics",
                    "27AAACL4444A1Z5",
                    8000,
                    720,
                    720,
                    0,
                    "Y",
                ],
                [
                    "2026-10",
                    "invoice",
                    "SUP-107",
                    "2026-10-18",
                    "Delayed Pay Vendor",
                    "27AAACD5555A1Z6",
                    10000,
                    900,
                    900,
                    0,
                    "Y",
                ],
                [
                    "2026-10",
                    "credit_note",
                    "SUP-CN-01",
                    "2026-10-25",
                    "Bharat Steel Traders",
                    "27AAACB1234A1Z5",
                    2000,
                    180,
                    180,
                    0,
                    "Y",
                ],
                [
                    "2026-10",
                    "invoice",
                    "PORTAL-EXTRA-9",
                    "2026-10-22",
                    "Unknown Portal Party",
                    "27AAACU1111A1Z7",
                    5000,
                    450,
                    450,
                    0,
                    "Y",
                ],
            ],
        )
        assert (
            client.post(
                "/api/v1/gst/datasets/upload",
                headers=acct_h,
                data={"source_type": "gstr2b", "return_period": "2026-10"},
                files={
                    "file": (
                        "gstr2b_oct.xlsx",
                        g2b_xlsx,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
            ).status_code
            == 201
        )

        # 4. Ingest GSTR-3B (with tax shortfall variance vs GSTR-1) & E-Way Bills via JSON
        # Net GSTR-1 = SAL-201(100k, C+S 18k) + SAL-203(80k, IGST 14.4k) - SAL-CN-01(10k, 1.8k)
        #           = Taxable 170,000, IGST 12,600, CGST 9,000, SGST 9,000 (Total Tax 30,600)
        # GSTR-3B declares 160,000 & IGST 10,800 -> taxable_value_diff & tax_amount_diff!
        assert (
            client.post(
                "/api/v1/gst/datasets/ingest",
                headers=acct_h,
                json={
                    "source_type": "gstr3b",
                    "return_period": "2026-10",
                    "records": [
                        {
                            "doc_kind": "return_summary",
                            "return_period": "2026-10",
                            "invoice_number": "GSTR3B-2026-10",
                            "invoice_date": "2026-11-20",
                            "own_gstin": own_gstin,
                            "taxable_value": 160000,
                            "igst_amount": 10800,
                            "cgst_amount": 9000,
                            "sgst_amount": 9000,
                        }
                    ],
                },
            ).status_code
            == 201
        )
        assert (
            client.post(
                "/api/v1/gst/datasets/ingest",
                headers=acct_h,
                json={
                    "source_type": "eway_bill",
                    "return_period": "2026-10",
                    "records": [
                        {
                            "doc_kind": "eway_bill",
                            "return_period": "2026-10",
                            "invoice_number": "SAL-201",
                            "invoice_date": "2026-10-04",
                            "party_name": "Alpha Buyers Pvt Ltd",
                            "party_gstin": "27AAACA8888A1Z1",
                            "ewb_number": "141000222333",
                            "ewb_status": "active",
                            "taxable_value": 100000,
                            "cgst_amount": 9000,
                            "sgst_amount": 9000,
                        },
                        {
                            "doc_kind": "eway_bill",
                            "return_period": "2026-10",
                            "invoice_number": "SAL-ORPHAN-999",
                            "invoice_date": "2026-10-27",
                            "party_name": "Unbilled Dispatch",
                            "party_gstin": "27AAACA8888A1Z1",
                            "ewb_number": "141000999888",
                            "ewb_status": "active",
                            "taxable_value": 55000,
                            "cgst_amount": 4950,
                            "sgst_amount": 4950,
                        },
                    ],
                },
            ).status_code
            == 201
        )

        # 5. Execute 6-Way Reconciliation first, then Upload GST Notice ASMT-10 PDF
        run_res = client.post(
            "/api/v1/gst/reconcile",
            headers=acct_h,
            json={"return_period": "2026-10", "as_of_date": "2026-11-25", "sync_from_tally": True},
        )
        assert run_res.status_code == 201, run_res.text
        run = run_res.json()
        assert run["review_status"] == GstReviewStatus.PENDING_REVIEW.value

        notice_pdf = _render_text_to_pdf_bytes(
            "GOVERNMENT OF INDIA - FORM GST ASMT-10\n"
            "Reference No: ZA2711260012345\n"
            "Section 61 Scrutiny of Returns\n"
            f"GSTIN: {own_gstin}\n"
            "Tax Period: 2026-10\n"
            "Issue Date: 2026-11-22\n"
            "Response Due Date: 2026-12-22\n"
            "Tax Demand: 9500.00\n"
            "Interest: 450.00\n"
            "Penalty: 0.00\n"
        )
        n_res = client.post(
            "/api/v1/gst/notices/upload",
            headers=acct_h,
            files={"file": ("asmt10_oct2026.pdf", notice_pdf, "application/pdf")},
        )
        assert n_res.status_code == 201, n_res.text
        notice = n_res.json()
        assert notice["notice_number"] == "ZA2711260012345"
        assert notice["notice_type"] == "ASMT-10"
        assert notice["response_due_date"] == "2026-12-22"
        assert notice["status"] == GstNoticeStatus.WORKING_PREPARED.value
        assert len(notice["discrepancy_summary"]) > 0

        # Re-run reconciliation after notice upload so Check 6 populates in run items!
        run2_res = client.post(
            "/api/v1/gst/reconcile",
            headers=acct_h,
            json={"return_period": "2026-10", "as_of_date": "2026-11-25", "sync_from_tally": False},
        )
        assert run2_res.status_code == 201
        run2_id = run2_res.json()["id"]

        items = client.get(f"/api/v1/gst/runs/{run2_id}/items", headers=acct_h).json()
        by_cat_inv = {(i["check_category"], i["invoice_number"]): i for i in items}

        # Verify ALL 6 CHECKS & ALL Discrepancy Classes:
        # Check 1: Purchase vs GSTR-2B
        assert (
            by_cat_inv[("purchase_vs_2b", "SUP-101")]["discrepancy_type"]
            == GstDiscrepancyType.MATCHED.value
        )
        assert (
            by_cat_inv[("purchase_vs_2b", "SUP 101")]["discrepancy_type"]
            == GstDiscrepancyType.DUPLICATE_INVOICE.value
        )
        assert (
            by_cat_inv[("purchase_vs_2b", "SUP-102")]["discrepancy_type"]
            == GstDiscrepancyType.MISSING_INVOICE.value
        )
        assert (
            by_cat_inv[("purchase_vs_2b", "SUP-103")]["discrepancy_type"]
            == GstDiscrepancyType.MATCHED.value
        )
        assert "gstin_mismatch" in by_cat_inv[("purchase_vs_2b", "SUP-104")]["discrepancy_flags"]
        assert "tax_amount_diff" in by_cat_inv[("purchase_vs_2b", "SUP-104")]["discrepancy_flags"]
        assert (
            "tax_classification_mismatch"
            in by_cat_inv[("purchase_vs_2b", "SUP-105")]["discrepancy_flags"]
        )
        assert by_cat_inv[("purchase_vs_2b", "SUP-106")]["is_timing_difference"] is True
        assert (
            by_cat_inv[("purchase_vs_2b", "PORTAL-EXTRA-9")]["discrepancy_type"]
            == GstDiscrepancyType.UNMATCHED_RECORD.value
        )

        # Check 2: Sales vs GSTR-1 (Credit Note, Missing Invoice in 1, Unmatched in 1)
        assert (
            by_cat_inv[("sales_vs_1", "SAL-201")]["discrepancy_type"]
            == GstDiscrepancyType.MATCHED.value
        )
        assert (
            by_cat_inv[("sales_vs_1", "SAL-202")]["discrepancy_type"]
            == GstDiscrepancyType.MISSING_INVOICE.value
        )
        assert (
            by_cat_inv[("sales_vs_1", "SAL-203")]["discrepancy_type"]
            == GstDiscrepancyType.UNMATCHED_RECORD.value
        )
        assert by_cat_inv[("sales_vs_1", "SAL-CN-01")]["is_credit_note"] is True
        assert (
            by_cat_inv[("sales_vs_1", "SAL-CN-01")]["discrepancy_type"]
            == GstDiscrepancyType.MATCHED.value
        )

        # Check 3: GSTR-1 vs GSTR-3B
        g3b_item = by_cat_inv[("gstr1_vs_3b", "GSTR1-VS-3B-2026-10")]
        assert "taxable_value_diff" in g3b_item["discrepancy_flags"]
        assert "tax_amount_diff" in g3b_item["discrepancy_flags"]
        assert g3b_item["taxable_variance"] == "10000.0000"  # 170k - 160k
        assert g3b_item["tax_variance"] == "1800.0000"  # 30,600 - 28,800

        # Check 4: GSTR-1 vs E-Way Bill
        assert (
            by_cat_inv[("gstr1_vs_ewb", "SAL-201")]["discrepancy_type"]
            == GstDiscrepancyType.MATCHED.value
        )
        assert (
            by_cat_inv[("gstr1_vs_ewb", "SAL-203")]["discrepancy_type"]
            == GstDiscrepancyType.MISSING_INVOICE.value
        )
        assert (
            by_cat_inv[("gstr1_vs_ewb", "SAL-ORPHAN-999")]["discrepancy_type"]
            == GstDiscrepancyType.UNMATCHED_RECORD.value
        )

        # Check 5: ITC Eligibility & Reversal (Amount match alone != Eligible ITC!)
        assert (
            by_cat_inv[("itc_eligibility", "SUP-101")]["itc_status"] == GstItcStatus.ELIGIBLE.value
        )
        assert (
            by_cat_inv[("itc_eligibility", "SUP-102")]["itc_status"]
            == GstItcStatus.DEFERRED_NOT_IN_2B.value
        )
        # SUP-103 matched GSTR-2B 100%, yet blocked u/s 17(5)!
        assert (
            by_cat_inv[("itc_eligibility", "SUP-103")]["itc_status"]
            == GstItcStatus.INELIGIBLE_BLOCKED.value
        )
        assert by_cat_inv[("itc_eligibility", "SUP-103")]["eligible_itc_amount"] == "0.0000"
        # SUP-107 matched GSTR-2B, yet >180 days unpaid -> Rule 37 reversal required!
        assert (
            by_cat_inv[("itc_eligibility", "SUP-107")]["itc_status"]
            == GstItcStatus.REVERSAL_REQUIRED.value
        )
        assert (
            by_cat_inv[("itc_eligibility", "SUP-CN-01")]["itc_status"]
            == GstItcStatus.REVERSAL_REQUIRED.value
        )

        # Check 6: Notice Management recon entry
        assert ("notice_management", "ZA2711260012345") in by_cat_inv

        # 6. Accuracy Report & XLSX/PDF Report Exports
        acc = client.get(f"/api/v1/gst/runs/{run2_id}/accuracy-report", headers=acct_h).json()
        assert len(acc["categories"]) == 6
        assert {c["check_category"] for c in acc["categories"]} == {
            c.value for c in GstCheckCategory
        }
        assert "NEVER auto-submitted" in acc["non_auto_submission_notice"]

        xlsx_res = client.get(f"/api/v1/gst/runs/{run2_id}/export?format=xlsx", headers=acct_h)
        assert xlsx_res.status_code == 200
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_res.content))
        assert {
            "Accuracy Summary",
            "Recon Statements",
            "Exceptions & Variance",
            "ITC Eligibility Report",
            "GST Notice Working",
        } <= set(wb.sheetnames)
        wb.close()

        pdf_res = client.get(f"/api/v1/gst/runs/{run2_id}/export?format=pdf", headers=acct_h)
        assert pdf_res.status_code == 200
        assert pdf_res.content.startswith(b"%PDF")
        pdf_doc = fitz.open(stream=pdf_res.content, filetype="pdf")
        assert "GST RECONCILIATION" in "\n".join(p.get_text() for p in pdf_doc)
        pdf_doc.close()

        # 7. Accountant Review Gate & Tenant Isolation
        assert (
            client.post(
                f"/api/v1/gst/runs/{run2_id}/review",
                headers=emp_h,
                json={"approve": True},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/gst/notices/{notice['id']}/review",
                headers=emp_h,
                json={"approve": True},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/gst/runs/{run2_id}/review",
                headers=acct_h,
                json={"approve": True, "notes": "Reviewed all 6 checks and blocked ITC u/s 17(5)"},
            ).json()["review_status"]
            == GstReviewStatus.APPROVED.value
        )
        assert (
            client.post(
                f"/api/v1/gst/notices/{notice['id']}/review",
                headers=acct_h,
                json={
                    "approve": True,
                    "notes": "ASMT-10 working papers approved for manual filing",
                },
            ).json()["status"]
            == GstNoticeStatus.APPROVED.value
        )

        # Multi-tenant isolation
        other = _register_verify_login(client, full_name="Other", email="other@gst.example")
        other_h = {"Authorization": f"Bearer {other['access_token']}"}
        other_org_id = client.post(
            "/api/v1/organizations", headers=other_h, json={"name": "Other GST Org"}
        ).json()["id"]
        other_org_h = {**other_h, "X-Organization-ID": other_org_id}
        assert client.get("/api/v1/gst/dashboard", headers=other_org_h).json()["runs"] == []
        assert (
            client.get(
                f"/api/v1/gst/runs/{run2_id}/accuracy-report", headers=other_org_h
            ).status_code
            == 404
        )
