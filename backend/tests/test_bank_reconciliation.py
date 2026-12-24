"""Tests for Bank Reconciliation: XLSX/CSV/PDF, 1-1/1-N/N-1 matching, precision/recall, & Tally."""

from __future__ import annotations

import csv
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
from app.modules.reconciliation.models import (  # noqa: E402
    ReconciliationMatchStatus,
    ReconciliationMatchType,
)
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


def _make_bank_xlsx(rows: list[list[Any]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "BankStatement"
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _make_bank_csv(rows: list[list[Any]]) -> bytes:
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    return buf.getvalue().encode("utf-8")


def _make_extractable_bank_pdf(lines: list[str]) -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    y = 60
    for ln in lines:
        page.insert_text((40, y), ln, fontsize=10)
        y += 18
    data = bytes(doc.tobytes())
    doc.close()
    return data


def _make_blank_pdf() -> bytes:
    doc = fitz.open()
    doc.new_page()
    data = bytes(doc.tobytes())
    doc.close()
    return data


@pytest.fixture()
def recon_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[TestClient, sessionmaker[Session], Path], None, None]:
    db_file = tmp_path / "recon.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)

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
    app.dependency_overrides[get_settings] = lambda: test_settings

    with TestClient(app) as client:
        yield client, session_local, tmp_path

    app.dependency_overrides.clear()
    get_settings.cache_clear()
    engine.dispose()


def _setup_recon_org_and_tally(
    client: TestClient, tmp_path: Path, tally_url: str
) -> tuple[dict[str, dict[str, str]], str, str, TallyAgentRunner]:
    owner = _register_verify_login(client, full_name="Owner", email="owner@recon.example")
    owner_h = {"Authorization": f"Bearer {owner['access_token']}"}
    org_id = client.post(
        "/api/v1/organizations", headers=owner_h, json={"name": "Recon Auto Org"}
    ).json()["id"]
    owner_org_h = {**owner_h, "X-Organization-ID": org_id}

    roles: dict[str, dict[str, str]] = {"owner": owner_org_h}
    for role in ("accountant", "reviewer", "checker"):
        email = f"{role}@recon.example"
        inv = client.post(
            "/api/v1/users/invitations",
            headers=owner_org_h,
            json={"email": email, "role": role},
        ).json()
        sess = _register_verify_login(client, full_name=role.title(), email=email)
        assert (
            client.post(
                "/api/v1/users/invitations/accept",
                headers={"Authorization": f"Bearer {sess['access_token']}"},
                json={"token": inv["invite_token"]},
            ).status_code
            == 200
        )
        roles[role] = {
            "Authorization": f"Bearer {sess['access_token']}",
            "X-Organization-ID": org_id,
        }

    reg = client.post(
        "/api/v1/integrations/tally/connections",
        headers=owner_org_h,
        json={"name": "Recon Tally Connector"},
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
        execution_log_path=tmp_path / "recon_agent.jsonl",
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
    return roles, org_id, conn_id, runner


def test_115_synthetic_txns_precision_recall_and_matching_types(
    recon_env: tuple[TestClient, sessionmaker[Session], Path],
) -> None:
    client, session_local, tmp_path = recon_env
    state = MockTallyState()
    base_dt = date.today() - timedelta(days=20)

    with MockTallyServer(state) as server:
        roles, org_id, conn_id, runner = _setup_recon_org_and_tally(client, tmp_path, server.url)
        acct_h = roles["accountant"]
        rev_h = roles["reviewer"]
        chk_h = roles["checker"]
        org_uuid = uuid.UUID(org_id)
        conn_uuid = uuid.UUID(conn_id)

        bank_rows: list[list[Any]] = [
            ["Txn Date", "Description", "UTR No", "Party", "Debit", "Credit"]
        ]
        ground_truth: dict[int, set[str]] = {}
        similar_party_bank_rows: set[int] = set()
        duplicate_bank_rows: set[int] = set()
        unmatched_bank_rows: set[int] = set()

        with session_local() as db:

            def add_voucher(
                *,
                ext_ref: str,
                v_type: TallyVoucherType,
                v_date: date,
                party: str,
                amt: Decimal,
                narration: str,
            ) -> None:
                db.add(
                    TallyVoucher(
                        organization_id=org_uuid,
                        connection_id=conn_uuid,
                        direction="inbound",
                        voucher_type=v_type,
                        voucher_number=ext_ref,
                        external_reference=ext_ref,
                        voucher_date=v_date,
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

            row_idx = 0

            # A. 50 Exact 1-to-1 matches (odd=Vendor Payment DR, even=Customer Receipt CR)
            for i in range(1, 51):
                amt = Decimal(f"{1000 + i * 37}.00")
                vdate = base_dt + timedelta(days=i % 15)
                is_sales = i % 2 == 0
                party = "Acme Customer Ltd" if is_sales else "Beta Vendor LLP"
                code = f"INV-EX-{i:03d}" if is_sales else f"BILL-EX-{i:03d}"
                utr = f"UTREX{i:06d}"
                add_voucher(
                    ext_ref=code,
                    v_type=TallyVoucherType.SALES if is_sales else TallyVoucherType.PURCHASE,
                    v_date=vdate,
                    party=party,
                    amt=amt,
                    narration=f"Settlement ref {code} {utr}",
                )
                row_idx += 1
                dr = 0 if is_sales else float(amt)
                cr = float(amt) if is_sales else 0
                bank_rows.append(
                    [
                        vdate.isoformat(),
                        f"NEFT/{utr}/{party}/{code}",
                        utr,
                        party,
                        dr,
                        cr,
                    ]
                )
                ground_truth[row_idx] = {code}

            # B. 10 Partial payments (one_to_one, partial amount with invoice reference)
            for i in range(1, 11):
                full_amt = Decimal(f"{8000 + i * 200}.00")
                part_amt = Decimal(f"{3000 + i * 100}.00")
                vdate = base_dt + timedelta(days=i)
                code = f"INV-PART-{i:03d}"
                add_voucher(
                    ext_ref=code,
                    v_type=TallyVoucherType.SALES,
                    v_date=vdate,
                    party="Acme Customer Ltd",
                    amt=full_amt,
                    narration=f"Invoice {code} partial eligible",
                )
                row_idx += 1
                bank_rows.append(
                    [
                        (vdate + timedelta(days=2)).isoformat(),
                        f"NEFT/UTRPT{i:05d}/Acme Customer Ltd/Part pay {code}",
                        f"UTRPT{i:05d}",
                        "Acme Customer Ltd",
                        0,
                        float(part_amt),
                    ]
                )
                ground_truth[row_idx] = {code}

            # C. 10 One-to-Many (1 bank payment pays 2 invoices together -> one_to_many)
            for i in range(1, 11):
                vdate = base_dt + timedelta(days=i % 10)
                amt_a = Decimal(f"{1100 + i * 25}.00")
                amt_b = Decimal(f"{2200 + i * 45}.00")
                code_a = f"INV-BUNA-{i:03d}"
                code_b = f"INV-BUNB-{i:03d}"
                add_voucher(
                    ext_ref=code_a,
                    v_type=TallyVoucherType.SALES,
                    v_date=vdate,
                    party="Acme Customer Ltd",
                    amt=amt_a,
                    narration=f"Bundle A {code_a}",
                )
                add_voucher(
                    ext_ref=code_b,
                    v_type=TallyVoucherType.SALES,
                    v_date=vdate + timedelta(days=1),
                    party="Acme Customer Ltd",
                    amt=amt_b,
                    narration=f"Bundle B {code_b}",
                )
                row_idx += 1
                bank_rows.append(
                    [
                        (vdate + timedelta(days=3)).isoformat(),
                        f"RTGS/UTRBUN{i:04d}/Acme Customer Ltd/{code_a} & {code_b}",
                        f"UTRBUN{i:04d}",
                        "Acme Customer Ltd",
                        0,
                        float(amt_a + amt_b),
                    ]
                )
                ground_truth[row_idx] = {code_a, code_b}

            # D. 10 Many-to-One (20 bank payments: 2 payments per vendor bill -> many_to_one)
            for i in range(1, 11):
                vdate = base_dt + timedelta(days=i % 8)
                p1 = Decimal(f"{1500 + i * 19}.00")
                p2 = Decimal(f"{2500 + i * 29}.00")
                code = f"BILL-M2O-{i:03d}"
                add_voucher(
                    ext_ref=code,
                    v_type=TallyVoucherType.PURCHASE,
                    v_date=vdate,
                    party="Beta Vendor LLP",
                    amt=p1 + p2,
                    narration=f"Split payable bill {code}",
                )
                for tranche_idx, tranche_amt in enumerate((p1, p2), start=1):
                    row_idx += 1
                    bank_rows.append(
                        [
                            (vdate + timedelta(days=tranche_idx)).isoformat(),
                            f"IMPS/UTRM2O{i:02d}{tranche_idx}/Beta Vendor LLP/{code}",
                            f"UTRM2O{i:02d}{tranche_idx}",
                            "Beta Vendor LLP",
                            float(tranche_amt),
                            0,
                        ]
                    )
                    ground_truth[row_idx] = {code}

            # E. 10 Date-difference matches (bank settles 5-14 days after invoice date)
            for i in range(1, 11):
                amt = Decimal(f"{4100 + i * 53}.00")
                vdate = base_dt
                code = f"INV-LAG-{i:03d}"
                add_voucher(
                    ext_ref=code,
                    v_type=TallyVoucherType.SALES,
                    v_date=vdate,
                    party="Acme Customer Ltd",
                    amt=amt,
                    narration=f"Delayed collection {code}",
                )
                row_idx += 1
                bank_rows.append(
                    [
                        (vdate + timedelta(days=4 + i)).isoformat(),
                        f"NEFT/UTRLAG{i:05d}/Acme Customer Ltd/{code}",
                        f"UTRLAG{i:05d}",
                        "Acme Customer Ltd",
                        0,
                        float(amt),
                    ]
                )
                ground_truth[row_idx] = {code}

            # F. 5 Exact duplicate bank entries (mirroring first 5 rows -> must be ignored)
            for dup_src_idx in range(1, 6):
                row_idx += 1
                bank_rows.append(list(bank_rows[dup_src_idx]))
                duplicate_bank_rows.add(row_idx)

            # G. 5 Similar party name traps + 5 anonymous unmatched distractors (0 valid match)
            for i in range(1, 6):
                trap_amt = Decimal(f"{9100 + i * 11}.00")
                trap_date = base_dt + timedelta(days=i)
                add_voucher(
                    ext_ref=f"INV-TRAP-{i:03d}",
                    v_type=TallyVoucherType.SALES,
                    v_date=trap_date,
                    party="Acme Customer Ltd",
                    amt=trap_amt,
                    narration="Acme Customer regular sale",
                )
                row_idx += 1
                bank_rows.append(
                    [
                        trap_date.isoformat(),
                        f"NEFT/UTRTRP{i:04d}/Acme Trading Pvt Ltd",
                        f"UTRTRP{i:04d}",
                        "Acme Trading Pvt Ltd",
                        0,
                        float(trap_amt),
                    ]
                )
                similar_party_bank_rows.add(row_idx)

            for i in range(1, 6):
                row_idx += 1
                bank_rows.append(
                    [
                        (base_dt + timedelta(days=i)).isoformat(),
                        f"BANK CHARGES UNMATCHED #{i}",
                        f"UTRCHG{i:04d}",
                        "",
                        float(Decimal(f"{199 + i * 7}.00")),
                        0,
                    ]
                )
                unmatched_bank_rows.add(row_idx)

            db.commit()

        assert len(bank_rows) - 1 == 115  # >= 100 synthetic bank transactions

        # 1. Sync Tally accounting entries
        sync_res = client.post(
            f"/api/v1/reconciliation/tally-entries/sync?tally_connection_id={conn_id}",
            headers=acct_h,
        )
        assert sync_res.status_code == 200
        assert len(sync_res.json()) >= 95

        # 2. Upload 115-row XLSX bank statement
        xlsx_bytes = _make_bank_xlsx(bank_rows)
        up_res = client.post(
            "/api/v1/reconciliation/statements/upload",
            headers=acct_h,
            data={"bank_ledger_name": "HDFC Bank", "tally_connection_id": conn_id},
            files={
                "file": (
                    "bank_115.xlsx",
                    xlsx_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert up_res.status_code == 201, up_res.text
        stmt = up_res.json()
        assert stmt["total_transactions"] == 115
        assert stmt["duplicate_transactions"] == 5

        # 3. Run Automatic Precision-Prioritized Matching
        auto_res = client.post(
            "/api/v1/reconciliation/matches/auto",
            headers=acct_h,
            json={"statement_id": stmt["id"], "max_date_diff_days": 35, "min_confidence": 0.78},
        )
        assert auto_res.status_code == 200, auto_res.text
        matches = auto_res.json()

        # Verify all 3 matching types + partial payments are discovered and explainable
        types_found = {m["match_type"] for m in matches}
        assert {
            ReconciliationMatchType.ONE_TO_ONE.value,
            ReconciliationMatchType.ONE_TO_MANY.value,
            ReconciliationMatchType.MANY_TO_ONE.value,
        } <= types_found
        assert any(m["is_partial_payment"] for m in matches)
        assert all(m["status"] == ReconciliationMatchStatus.SUGGESTED.value for m in matches)
        assert all(m["explanation"].get("summary") for m in matches)

        # Measure Precision & Recall across all 115 transactions
        tp = 0
        fp = 0
        matched_gt_rows: set[int] = set()
        for m in matches:
            bank_nums = [b["row_number"] for b in m["bank_transactions"]]
            entry_codes = {e["voucher_number"] for e in m["accounting_entries"]}
            for rnum in bank_nums:
                if (
                    rnum in duplicate_bank_rows
                    or rnum in similar_party_bank_rows
                    or rnum in unmatched_bank_rows
                ):
                    fp += 1
                elif ground_truth.get(rnum) == entry_codes:
                    tp += 1
                    matched_gt_rows.add(rnum)
                else:
                    fp += 1

        total_gt_matchable_rows = len(ground_truth)  # 100 true matchable rows
        precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        recall = len(matched_gt_rows) / total_gt_matchable_rows
        assert precision >= 0.98, f"Expected precision >= 0.98, got {precision:.3f} (fp={fp})"
        assert recall >= 0.90, f"Expected recall >= 0.90, got {recall:.3f}"
        assert precision >= recall

        # 4. Accept first Receipt match -> Prepare Settlement -> Reviewer -> Checker -> Tally
        receipt_match = next(
            m
            for m in matches
            if m["match_type"] == ReconciliationMatchType.ONE_TO_ONE.value
            and not m["is_partial_payment"]
            and m["bank_transactions"][0]["direction"] == "credit"
        )
        acc = client.post(
            f"/api/v1/reconciliation/matches/{receipt_match['id']}/accept",
            headers=acct_h,
        )
        assert acc.status_code == 200
        assert acc.json()["status"] == ReconciliationMatchStatus.ACCEPTED.value

        prep = client.post(
            f"/api/v1/reconciliation/matches/{receipt_match['id']}/prepare-settlement",
            headers=acct_h,
            json={"bank_ledger_name": "HDFC Bank"},
        )
        assert prep.status_code == 200, prep.text
        assert prep.json()["status"] == ReconciliationMatchStatus.PENDING_REVIEWER.value

        assert (
            client.post(
                f"/api/v1/reconciliation/matches/{receipt_match['id']}/reviewer-approve",
                headers=rev_h,
                json={"comment": "Verified bank UTR"},
            ).status_code
            == 200
        )
        # Reviewer cannot self-approve as Checker
        assert (
            client.post(
                f"/api/v1/reconciliation/matches/{receipt_match['id']}/checker-approve",
                headers={**rev_h, "Idempotency-Key": "self-recon"},
                json={},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/reconciliation/matches/{receipt_match['id']}/checker-approve",
                headers={**chk_h, "Idempotency-Key": "chk-recon-1"},
                json={"comment": "Post receipt settlement"},
            ).status_code
            == 200
        )
        runner.run_once()
        ws_after = client.get(
            f"/api/v1/reconciliation/workspace?statement_id={stmt['id']}", headers=acct_h
        ).json()
        posted_m = next(m for m in ws_after["matches"] if m["id"] == receipt_match["id"])
        assert posted_m["status"] == ReconciliationMatchStatus.POSTED.value
        assert posted_m["posting_result"]["tally_guid"] is not None
        assert any(v["voucher_type"] == "Receipt" for v in state.imported_vouchers)


def test_csv_extractable_pdf_manual_multi_select_and_reject(
    recon_env: tuple[TestClient, sessionmaker[Session], Path],
) -> None:
    client, session_local, tmp_path = recon_env
    state = MockTallyState()
    today = date.today()

    with MockTallyServer(state) as server:
        roles, org_id, conn_id, runner = _setup_recon_org_and_tally(client, tmp_path, server.url)
        acct_h = roles["accountant"]
        rev_h = roles["reviewer"]
        chk_h = roles["checker"]

        # Create 2 Purchase bills in Tally for manual 1-to-many vendor settlement via CSV
        with session_local() as db:
            bills_seed = (
                ("BILL-MAN-1", Decimal("1200.00")),
                ("BILL-MAN-2", Decimal("800.00")),
            )
            for code, amt in bills_seed:
                db.add(
                    TallyVoucher(
                        organization_id=uuid.UUID(org_id),
                        connection_id=uuid.UUID(conn_id),
                        direction="inbound",
                        voucher_type=TallyVoucherType.PURCHASE,
                        voucher_number=code,
                        external_reference=code,
                        voucher_date=today,
                        party_ledger_name="Beta Vendor LLP",
                        narration=f"Vendor bill {code}",
                        total_amount=amt,
                        entries=[
                            {
                                "ledger_name": "Purchase Account",
                                "amount": f"{amt:.2f}",
                                "is_debit": True,
                            },
                            {
                                "ledger_name": "Beta Vendor LLP",
                                "amount": f"{amt:.2f}",
                                "is_debit": False,
                            },
                        ],
                        posting_status=TallyVoucherPostingStatus.SYNCED,
                    )
                )
            db.commit()

        sync_entries = client.post(
            f"/api/v1/reconciliation/tally-entries/sync?tally_connection_id={conn_id}",
            headers=acct_h,
        ).json()
        bill_ids = [
            e["id"] for e in sync_entries if e["voucher_number"] in ("BILL-MAN-1", "BILL-MAN-2")
        ]
        assert len(bill_ids) == 2

        # 1. CSV Bank Statement + Manual multi-row match (1 bank payment -> 2 bills)
        csv_bytes = _make_bank_csv(
            [
                ["Date", "Narration", "Reference", "Debit", "Credit"],
                [
                    today.isoformat(),
                    "NEFT Vendor Batch Beta Vendor LLP",
                    "UTRMAN01",
                    "2000.00",
                    "0",
                ],
            ]
        )
        csv_stmt = client.post(
            "/api/v1/reconciliation/statements/upload",
            headers=acct_h,
            data={"bank_ledger_name": "HDFC Bank", "tally_connection_id": conn_id},
            files={"file": ("statement.csv", csv_bytes, "text/csv")},
        )
        assert csv_stmt.status_code == 201
        csv_txn_id = csv_stmt.json()["transactions"][0]["id"]

        man_res = client.post(
            "/api/v1/reconciliation/matches/manual",
            headers=acct_h,
            json={
                "statement_id": csv_stmt.json()["id"],
                "bank_transaction_ids": [csv_txn_id],
                "accounting_entry_ids": bill_ids,
                "notes": "Paid 2 vendor bills in single NEFT",
            },
        )
        assert man_res.status_code == 201
        man_id = man_res.json()["id"]
        assert man_res.json()["match_type"] == ReconciliationMatchType.ONE_TO_MANY.value
        assert man_res.json()["amount_difference"] == "0.0000"

        # Prepare Payment settlement voucher & approve through Tally
        assert (
            client.post(
                f"/api/v1/reconciliation/matches/{man_id}/prepare-settlement",
                headers=acct_h,
                json={"bank_ledger_name": "HDFC Bank"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/reconciliation/matches/{man_id}/reviewer-approve",
                headers=rev_h,
                json={},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/reconciliation/matches/{man_id}/checker-approve",
                headers={**chk_h, "Idempotency-Key": "chk-man-pay"},
                json={},
            ).status_code
            == 200
        )
        runner.run_once()
        assert any(v["voucher_type"] == "Payment" for v in state.imported_vouchers)

        # 2. Extractable PDF Bank Statement parsing & Blank PDF rejection
        pdf_ok = _make_extractable_bank_pdf(
            [
                "HDFC BANK STATEMENT",
                f"{today.isoformat()} | NEFT/UTRPDF01/Acme Customer Ltd | CR | 1500.00 | REF-PDF-1",
            ]
        )
        pdf_res = client.post(
            "/api/v1/reconciliation/statements/upload",
            headers=acct_h,
            files={"file": ("statement.pdf", pdf_ok, "application/pdf")},
        )
        assert pdf_res.status_code == 201, pdf_res.text
        assert pdf_res.json()["file_format"] == "pdf"
        assert pdf_res.json()["total_transactions"] == 1

        bad_pdf = client.post(
            "/api/v1/reconciliation/statements/upload",
            headers=acct_h,
            files={"file": ("scanned.pdf", _make_blank_pdf(), "application/pdf")},
        )
        assert bad_pdf.status_code == 422
        assert bad_pdf.json()["code"] == "PDF_NOT_EXTRACTABLE"


def test_create_missing_settlement_ledgers_via_tally(
    recon_env: tuple[TestClient, sessionmaker[Session], Path],
) -> None:
    client, session_local, tmp_path = recon_env
    state = MockTallyState()
    today = date.today()

    with MockTallyServer(state) as server:
        roles, org_id, conn_id, runner = _setup_recon_org_and_tally(client, tmp_path, server.url)
        acct_h = roles["accountant"]

        # Seed a Sales voucher whose party ("Vincutt Tools") is NOT yet in Tally CoA.
        with session_local() as db:
            db.add(
                TallyVoucher(
                    organization_id=uuid.UUID(org_id),
                    connection_id=uuid.UUID(conn_id),
                    direction="inbound",
                    voucher_type=TallyVoucherType.SALES,
                    voucher_number="INV-VINC-1",
                    external_reference="INV-VINC-1",
                    voucher_date=today,
                    party_ledger_name="Vincutt Tools",
                    narration="Invoice to Vincutt Tools",
                    total_amount=Decimal("11800.00"),
                    entries=[
                        {"ledger_name": "Vincutt Tools", "amount": "11800.00", "is_debit": True},
                        {"ledger_name": "Sales Account", "amount": "11800.00", "is_debit": False},
                    ],
                    posting_status=TallyVoucherPostingStatus.SYNCED,
                )
            )
            db.commit()

        sync_entries = client.post(
            f"/api/v1/reconciliation/tally-entries/sync?tally_connection_id={conn_id}",
            headers=acct_h,
        ).json()
        sale_entry = next(e for e in sync_entries if e["voucher_number"] == "INV-VINC-1")

        csv_bytes = _make_bank_csv(
            [
                ["Date", "Narration", "Reference", "Debit", "Credit"],
                [today.isoformat(), "NEFT Receipt Vincutt Tools", "UTRVINC01", "0", "11800.00"],
            ]
        )
        stmt = client.post(
            "/api/v1/reconciliation/statements/upload",
            headers=acct_h,
            data={"bank_ledger_name": "Axis Bank", "tally_connection_id": conn_id},
            files={"file": ("axis.csv", csv_bytes, "text/csv")},
        )
        assert stmt.status_code == 201, stmt.text
        stmt_json = stmt.json()
        bank_txn_id = stmt_json["transactions"][0]["id"]

        match_res = client.post(
            "/api/v1/reconciliation/matches/manual",
            headers=acct_h,
            json={
                "statement_id": stmt_json["id"],
                "bank_transaction_ids": [bank_txn_id],
                "accounting_entry_ids": [sale_entry["id"]],
            },
        )
        assert match_res.status_code == 201, match_res.text
        match_id = match_res.json()["id"]

        # Preparing settlement before ledgers exist fails with UNKNOWN_SETTLEMENT_LEDGER.
        failed_prep = client.post(
            f"/api/v1/reconciliation/matches/{match_id}/prepare-settlement",
            headers=acct_h,
            json={"bank_ledger_name": "Axis Bank"},
        )
        assert failed_prep.status_code == 422
        assert failed_prep.json()["code"] == "UNKNOWN_SETTLEMENT_LEDGER"

        # 1-click ledger creation queues CREATE_LEDGER for both Axis Bank and Vincutt Tools.
        create_res = client.post(
            f"/api/v1/reconciliation/matches/{match_id}/create-missing-ledgers",
            headers=acct_h,
            json={"bank_ledger_name": "Axis Bank"},
        )
        assert create_res.status_code == 202, create_res.text
        create_body = create_res.json()
        assert create_body["explanation"]["ledger_creation_status"] == "creating_ledgers"
        assert create_body["explanation"]["ledger_creation_job_id"] is not None

        # Tally agent executes CREATE_LEDGER and refreshes masters into backend DB.
        runner.run_once()
        tally_created = {item["name"]: item["parent_name"] for item in state.created_ledgers}
        assert tally_created["Axis Bank"] == "Bank Accounts"
        assert tally_created["Vincutt Tools"] == "Sundry Debtors"

        ws_after = client.get(
            f"/api/v1/reconciliation/workspace?statement_id={stmt_json['id']}",
            headers=acct_h,
        ).json()
        refreshed_match = next(m for m in ws_after["matches"] if m["id"] == match_id)
        assert refreshed_match["explanation"]["ledger_creation_status"] == "ready"

        # Prepare settlement voucher now succeeds cleanly.
        prep_ok = client.post(
            f"/api/v1/reconciliation/matches/{match_id}/prepare-settlement",
            headers=acct_h,
            json={"bank_ledger_name": "Axis Bank"},
        )
        assert prep_ok.status_code == 200, prep_ok.text
        assert prep_ok.json()["status"] == ReconciliationMatchStatus.PENDING_REVIEWER.value
        assert prep_ok.json()["tally_voucher_id"] is not None
