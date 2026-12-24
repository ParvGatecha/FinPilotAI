"""Tests for Automated Excel/CSV Journal Entry Preparation, Mapping, Validation, and Tally."""

from __future__ import annotations

import csv
import io
import json
import sys
from collections.abc import Generator
from datetime import date
from pathlib import Path
from typing import Any

import openpyxl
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
from app.modules.accounting.models import JournalBatchStatus  # noqa: E402
from app.modules.accounting.router import get_journal_llm_suggester  # noqa: E402
from app.modules.authentication.supabase_client import (  # noqa: E402
    SupabaseAuthClient,
    get_supabase_auth_client,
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


class FakeJournalLLMSuggester:
    """Deterministic fake LLM suggester verifying advisory-only guardrails."""

    def suggest_ledger(
        self,
        *,
        description: str,
        source_ledger: str | None,
        amount: str,
        side: str,
        available_ledgers: list[str],
    ) -> dict[str, Any]:
        del source_ledger, amount, side, available_ledgers
        low = description.lower()
        if "cooling coil" in low:
            return {
                "suggested_ledger": "Repairs & Maintenance",
                "confidence": 0.88,
                "reason": "Cooling coil visit expense maps to Repairs & Maintenance.",
            }
        if "hallucinated" in low:
            return {
                "suggested_ledger": "Phantom NonExistent Ledger",
                "confidence": 0.99,
                "reason": "Test hallucination rejection.",
            }
        return {"suggested_ledger": None, "confidence": 0.0, "reason": "unknown"}


def _make_xlsx_bytes(sheets: dict[str, list[list[Any]]]) -> bytes:
    wb = openpyxl.Workbook()
    first = True
    for name, rows in sheets.items():
        ws = wb.active if first else wb.create_sheet(title=name)
        assert ws is not None
        ws.title = name
        first = False
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _make_csv_bytes(rows: list[list[Any]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")


@pytest.fixture()
def journal_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[TestClient, Path], None, None]:
    db_file = tmp_path / "journal_excel.db"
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
    app.dependency_overrides[get_journal_llm_suggester] = lambda: FakeJournalLLMSuggester()
    app.dependency_overrides[get_settings] = lambda: test_settings

    with TestClient(app) as client:
        yield client, tmp_path

    app.dependency_overrides.clear()
    get_settings.cache_clear()
    engine.dispose()


def _setup_org_and_tally(
    client: TestClient, tmp_path: Path, tally_url: str
) -> tuple[dict[str, dict[str, str]], str, TallyAgentRunner]:
    owner = _register_verify_login(client, full_name="Owner", email="owner@jrn.example")
    owner_h = {"Authorization": f"Bearer {owner['access_token']}"}
    org_id = client.post(
        "/api/v1/organizations", headers=owner_h, json={"name": "Journal Auto Org"}
    ).json()["id"]
    owner_org_h = {**owner_h, "X-Organization-ID": org_id}

    headers_by_role: dict[str, dict[str, str]] = {"owner": owner_org_h}
    for role in ("accountant", "reviewer", "checker"):
        email = f"{role}@jrn.example"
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
        headers_by_role[role] = {
            "Authorization": f"Bearer {sess['access_token']}",
            "X-Organization-ID": org_id,
        }

    reg = client.post(
        "/api/v1/integrations/tally/connections",
        headers=owner_org_h,
        json={"name": "Journal Tally Bridge"},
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
        execution_log_path=tmp_path / "journal_agent.jsonl",
    )
    runner = TallyAgentRunner(
        settings=settings,
        cloud_client=FinPilotCloudClient(
            settings=settings,
            transport=_FastApiAppTransport(client),
        ),
        tally_client=LocalTallyClient(
            base_url=settings.tally_base_url,
            timeout_seconds=1.0,
            max_retries=2,
            backoff_seconds=0.02,
        ),
    )
    return headers_by_role, conn_id, runner


def test_multi_sheet_excel_mapping_rules_fuzzy_llm_and_tally_posting(
    journal_env: tuple[TestClient, Path],
) -> None:
    client, tmp_path = journal_env
    state = MockTallyState()
    today = date.today().isoformat()

    with MockTallyServer(state) as server:
        roles, conn_id, runner = _setup_org_and_tally(client, tmp_path, server.url)
        acct_h = roles["accountant"]
        rev_h = roles["reviewer"]
        chk_h = roles["checker"]

        # Fetch Chart of Accounts from Tally (queues FETCH_CHART_OF_ACCOUNTS -> runner syncs)
        coa_res = client.get(
            f"/api/v1/accounting/journals/chart-of-accounts?tally_connection_id={conn_id}&refresh_from_tally=true",
            headers=acct_h,
        )
        assert coa_res.status_code == 200
        assert coa_res.json()["sync_job_id"] is not None
        runner.run_once()

        synced_coa = client.get(
            f"/api/v1/accounting/journals/chart-of-accounts?tally_connection_id={conn_id}",
            headers=acct_h,
        ).json()
        ledger_names = {entry["name"] for entry in synced_coa["ledgers"]}
        assert {"Cash", "Petty Cash", "Office Rent", "Electricity Expenses"} <= ledger_names

        # Create an organization keyword mapping rule
        rule_res = client.post(
            "/api/v1/accounting/journals/rules",
            headers=acct_h,
            json={
                "rule_name": "Fiber Internet Rule",
                "match_field": "description",
                "pattern": "airtel fiber",
                "target_ledger_name": "Telephone & Internet",
                "priority": 10,
            },
        )
        assert rule_res.status_code == 201

        # Multi-sheet workbook:
        # Sheet 1 ("Summary"): non-transaction summary
        # Sheet 2 ("Expense_Vouchers"): preamble + exact, typo/wrong, rule, and LLM rows
        xlsx_bytes = _make_xlsx_bytes(
            {
                "Summary": [
                    ["Quarterly Operational Expense Summary", "INR"],
                    ["Prepared By", "Operations Team"],
                ],
                "Expense_Vouchers": [
                    ["Company Expense Voucher Sheet", "", "", "", ""],
                    ["Txn Date", "Memo", "Acct Head", "Debit Amt", "Credit Amt"],
                    [today, "Monthly premise lease", "Office Rent", 15000.00, 0],
                    [today, "MSEB Power Bill March", "Electricity Expenss Typo", 2500.00, 0],
                    [today, "Airtel Fiber Broadband Bill", "", 1200.00, 0],
                    [today, "Cooling coil replacement visit", "", 1800.00, 0],
                    [today, "Cash paid from Petty Cash", "Petty Cash", 0, 20500.00],
                ],
            }
        )

        # Upload defaulting to first sheet ("Summary"), then switch worksheet & configure columns
        upload_res = client.post(
            "/api/v1/accounting/journals/upload",
            headers=acct_h,
            data={"use_llm_suggestions": "true"},
            files={
                "file": (
                    "ops_expenses.xlsx",
                    xlsx_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert upload_res.status_code == 201, upload_res.text
        batch = upload_res.json()
        assert batch["available_sheets"] == ["Summary", "Expense_Vouchers"]
        assert batch["selected_sheet"] == "Summary"

        # Switch to "Expense_Vouchers" and explicitly pass configurable column mapping
        cfg_res = client.patch(
            f"/api/v1/accounting/journals/batches/{batch['id']}/configure",
            headers=acct_h,
            json={
                "selected_sheet": "Expense_Vouchers",
                "column_mapping": {
                    "date": "Txn Date",
                    "description": "Memo",
                    "ledger": "Acct Head",
                    "debit": "Debit Amt",
                    "credit": "Credit Amt",
                },
                "use_llm_suggestions": True,
            },
        )
        assert cfg_res.status_code == 200, cfg_res.text
        parsed = cfg_res.json()
        assert parsed["selected_sheet"] == "Expense_Vouchers"
        assert parsed["header_row_index"] == 1
        assert parsed["is_balanced"] is True
        assert parsed["debit_total"] == "20500.0000"
        assert parsed["credit_total"] == "20500.0000"

        rows = {r["row_number"]: r for r in parsed["rows"]}
        # Row 3: exact ledger ("Office Rent")
        assert rows[3]["mapping_status"] == "matched"
        assert rows[3]["final_ledger"] == "Office Rent"
        # Row 4: incorrect ledger name ("Electricity Expenss Typo") -> unmapped + fuzzy suggestion!
        assert rows[4]["mapping_status"] == "suggested"
        assert rows[4]["final_ledger"] is None
        assert rows[4]["suggested_ledger"] == "Electricity Expenses"
        assert any(i["code"] == "INVALID_LEDGER_NAME" for i in rows[4]["validation_issues"])
        # Row 5: blank ledger matched by saved org rule ("airtel fiber" -> "Telephone & Internet")
        assert rows[5]["mapping_status"] == "rule_mapped"
        assert rows[5]["final_ledger"] == "Telephone & Internet"
        # Row 6: LLM suggested "Repairs & Maintenance", MUST NOT set final_ledger automatically
        assert rows[6]["suggestion_source"] == "llm"
        assert rows[6]["suggested_ledger"] == "Repairs & Maintenance"
        assert rows[6]["final_ledger"] is None
        assert rows[6]["llm_suggestion"]["advisory_only"] is True
        # Row 7: exact Cash ledger ("Petty Cash")
        assert rows[7]["final_ledger"] == "Petty Cash"

        # Trying to generate drafts before human confirmation of unmapped/LLM rows fails 422
        premature = client.post(
            f"/api/v1/accounting/journals/batches/{batch['id']}/generate-drafts",
            headers=acct_h,
            json={},
        )
        assert premature.status_code == 422

        # Accountant manually confirms row 4 ("Electricity Expenses") & rejects unknown ledger
        bad_map = client.patch(
            f"/api/v1/accounting/journals/batches/{batch['id']}/rows/map",
            headers=acct_h,
            json={"mappings": [{"row_id": rows[4]["id"], "final_ledger": "Does Not Exist"}]},
        )
        assert bad_map.status_code == 422

        manual_map = client.patch(
            f"/api/v1/accounting/journals/batches/{batch['id']}/rows/map",
            headers=acct_h,
            json={"mappings": [{"row_id": rows[4]["id"], "final_ledger": "Electricity Expenses"}]},
        )
        assert manual_map.status_code == 200
        # Accountant explicitly accepts LLM suggestion for Row 6
        accepted = client.post(
            f"/api/v1/accounting/journals/batches/{batch['id']}/accept-suggestions",
            headers=acct_h,
        )
        assert accepted.status_code == 200
        assert accepted.json()["unmapped_rows"] == 0
        assert accepted.json()["error_rows"] == 0
        assert accepted.json()["validation_report"]["ready_for_draft"] is True

        # Generate balanced Journal voucher draft -> Pending Reviewer
        drafted = client.post(
            f"/api/v1/accounting/journals/batches/{batch['id']}/generate-drafts",
            headers=acct_h,
            json={"narration_prefix": "Ops Exp"},
        )
        assert drafted.status_code == 200, drafted.text
        d_body = drafted.json()
        assert d_body["status"] == JournalBatchStatus.PENDING_REVIEWER.value
        assert len(d_body["draft_vouchers"]) == 1
        assert d_body["draft_vouchers"][0]["entry_count"] == 5

        # Reviewer approves -> Pending Checker
        rev = client.post(
            f"/api/v1/accounting/journals/batches/{batch['id']}/reviewer-approve",
            headers=rev_h,
            json={"comment": "Verified supporting expense vouchers"},
        )
        assert rev.status_code == 200
        assert rev.json()["status"] == JournalBatchStatus.PENDING_CHECKER.value

        # Reviewer cannot also Checker-approve (RBAC + workflow policy)
        self_chk = client.post(
            f"/api/v1/accounting/journals/batches/{batch['id']}/checker-approve",
            headers={**rev_h, "Idempotency-Key": "self-chk"},
            json={},
        )
        assert self_chk.status_code == 403

        # Checker approves -> queues POST_JOURNAL_VOUCHER job to Tally
        chk = client.post(
            f"/api/v1/accounting/journals/batches/{batch['id']}/checker-approve",
            headers={**chk_h, "Idempotency-Key": "chk-jrn-01"},
            json={"comment": "Approved for Tally Journal posting"},
        )
        assert chk.status_code == 200
        assert chk.json()["status"] == JournalBatchStatus.APPROVED.value

        # Tally agent executes queued job against MockTallyServer
        run_summary = runner.run_once()
        assert run_summary is not None
        posted = client.get(
            f"/api/v1/accounting/journals/batches/{batch['id']}", headers=acct_h
        ).json()
        assert posted["status"] == JournalBatchStatus.POSTED.value
        assert posted["draft_vouchers"][0]["posting_result"]["tally_guid"] is not None
        assert any(v["voucher_type"] == "Journal" for v in state.imported_vouchers)


def test_excel_missing_duplicates_invalid_amounts_unbalanced_and_csv_offset(
    journal_env: tuple[TestClient, Path],
) -> None:
    client, tmp_path = journal_env
    state = MockTallyState()
    today = date.today().isoformat()

    with MockTallyServer(state) as server:
        roles, conn_id, runner = _setup_org_and_tally(client, tmp_path, server.url)
        acct_h = roles["accountant"]

        # Sync Tally CoA first
        client.get(
            f"/api/v1/accounting/journals/chart-of-accounts?tally_connection_id={conn_id}&refresh_from_tally=true",
            headers=acct_h,
        )
        runner.run_once()

        # 1. Sheet with Missing values, Invalid amounts, Duplicate rows, Unbalanced totals,
        #    and Hallucinated LLM suggestion (discarded)
        problem_xlsx = _make_xlsx_bytes(
            {
                "ProblemRows": [
                    ["Date", "Description", "Ledger", "Debit", "Credit"],
                    [today, "Office Rent March", "Office Rent", "1000.00", "0"],
                    [today, "Office Rent March", "Office Rent", "1000.00", "0"],  # Duplicate
                    ["", "Missing date entry", "Cash", "0", "500.00"],  # Missing date
                    [today, "Bad amount entry", "Cash", "not-a-number", "0"],  # Invalid amount
                    [today, "Hallucinated item", "Wrong Ledger XYZ", "500.00", "0"],
                ]
            }
        )
        prob_res = client.post(
            "/api/v1/accounting/journals/upload",
            headers=acct_h,
            data={"use_llm_suggestions": "true"},
            files={
                "file": (
                    "problems.xlsx",
                    problem_xlsx,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert prob_res.status_code == 201, prob_res.text
        p = prob_res.json()
        assert p["duplicate_rows"] == 1
        assert p["error_rows"] >= 4
        assert p["is_balanced"] is False

        p_rows = {r["row_number"]: r for r in p["rows"]}
        assert p_rows[3]["is_duplicate"] is True
        assert p_rows[3]["duplicate_of_row"] == 2
        assert any(i["code"] == "MISSING_DATE" for i in p_rows[4]["validation_issues"])
        assert any(i["code"] == "INVALID_AMOUNT" for i in p_rows[5]["validation_issues"])
        assert p_rows[6]["final_ledger"] is None
        assert p_rows[6]["llm_suggestion"]["validated_tally_ledger"] is None

        # Excluding duplicates removes Row 3 from totals cleanly
        dedup = client.post(
            f"/api/v1/accounting/journals/batches/{p['id']}/exclude-duplicates",
            headers=acct_h,
        )
        assert dedup.status_code == 200
        assert dedup.json()["debit_total"] == "1500.0000"

        # 2. Pure Unbalanced Journal (valid ledgers, valid amounts, Dr != Cr) -> UNBALANCED_JOURNAL
        unbal_xlsx = _make_xlsx_bytes(
            {
                "Unbalanced": [
                    ["Date", "Description", "Ledger", "Debit", "Credit"],
                    [today, "Rent charge", "Office Rent", 5000.00, 0],
                    [today, "Partial cash entry", "Cash", 0, 4200.00],
                ]
            }
        )
        ub = client.post(
            "/api/v1/accounting/journals/upload",
            headers=acct_h,
            files={
                "file": (
                    "unbalanced.xlsx",
                    unbal_xlsx,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        ).json()
        assert ub["is_balanced"] is False
        assert ub["validation_report"]["variance"] == "800.00"
        gen_unbal = client.post(
            f"/api/v1/accounting/journals/batches/{ub['id']}/generate-drafts",
            headers=acct_h,
            json={},
        )
        assert gen_unbal.status_code == 422
        assert gen_unbal.json()["code"] == "UNBALANCED_JOURNAL"

        # 3. CSV Upload with Single Amount + Default Offset Ledger ("Petty Cash") -> auto-balanced
        csv_bytes = _make_csv_bytes(
            [
                ["Date", "Reference", "Description", "Ledger", "Amount"],
                [today, "CV-01", "Courier dispatch", "Travelling Expenses", "450.00"],
                [today, "CV-02", "Office paper reams", "Printing & Stationery", "850.00"],
            ]
        )
        csv_res = client.post(
            "/api/v1/accounting/journals/upload",
            headers=acct_h,
            data={
                "grouping_mode": "per_row_with_offset",
                "default_offset_ledger": "Petty Cash",
                "column_mapping_json": json.dumps(
                    {
                        "date": "Date",
                        "reference": "Reference",
                        "description": "Description",
                        "ledger": "Ledger",
                        "amount": "Amount",
                    }
                ),
            },
            files={"file": ("petty_cash.csv", csv_bytes, "text/csv")},
        )
        assert csv_res.status_code == 201, csv_res.text
        c_body = csv_res.json()
        assert c_body["available_sheets"] == ["CSV"]
        assert c_body["is_balanced"] is True
        assert c_body["debit_total"] == "1300.0000"
        assert c_body["credit_total"] == "1300.0000"
        csv_draft = client.post(
            f"/api/v1/accounting/journals/batches/{c_body['id']}/generate-drafts",
            headers=acct_h,
            json={},
        )
        assert csv_draft.status_code == 200, csv_draft.text
        assert len(csv_draft.json()["draft_vouchers"]) == 2


def test_create_missing_journal_ledgers_and_auto_revalidate(
    journal_env: tuple[TestClient, Path],
) -> None:
    client, tmp_path = journal_env
    state = MockTallyState()
    today = date.today().isoformat()

    with MockTallyServer(state) as server:
        roles, conn_id, runner = _setup_org_and_tally(client, tmp_path, server.url)
        acct_h = roles["accountant"]

        # Sync existing Tally Chart of Accounts (new ledgers do not exist yet).
        assert (
            client.get(
                f"/api/v1/accounting/journals/chart-of-accounts?tally_connection_id={conn_id}&refresh_from_tally=true",
                headers=acct_h,
            ).status_code
            == 200
        )
        runner.run_once()

        xlsx_bytes = _make_xlsx_bytes(
            {
                "Journals": [
                    ["Date", "Reference", "Description", "Ledger", "Debit", "Credit"],
                    [today, "JV-101", "Monthly facility rent", "Facility Rent Expense", 25000.0, 0],
                    [today, "JV-101", "Rent bank payment", "ICICI Corporate Bank", 0, 25000.0],
                ]
            }
        )
        upload_res = client.post(
            "/api/v1/accounting/journals/upload",
            headers=acct_h,
            data={"grouping_mode": "single_voucher"},
            files={
                "file": (
                    "missing_ledgers.xlsx",
                    xlsx_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert upload_res.status_code == 201, upload_res.text
        batch = upload_res.json()
        assert batch["unmapped_rows"] == 2
        assert batch["error_rows"] == 2

        # Per-row creation creates only Row 2's ledger ("Facility Rent Expense") first.
        first_row = batch["rows"][0]
        row_create_res = client.post(
            f"/api/v1/accounting/journals/batches/{batch['id']}/create-missing-ledgers?row_id={first_row['id']}",
            headers=acct_h,
        )
        assert row_create_res.status_code == 202, row_create_res.text
        runner.run_once()
        created_after_row = {item["name"]: item["parent_name"] for item in state.created_ledgers}
        assert created_after_row == {"Facility Rent Expense": "Indirect Expenses"}

        after_row_batches = client.get("/api/v1/accounting/journals/batches", headers=acct_h).json()
        after_row = next(b for b in after_row_batches if b["id"] == batch["id"])
        assert after_row["unmapped_rows"] == 1
        assert after_row["rows"][0]["final_ledger"] == "Facility Rent Expense"
        assert after_row["rows"][1]["final_ledger"] is None

        # Batch-wide creation finishes the remaining unmapped ledger ("ICICI Corporate Bank").
        create_res = client.post(
            f"/api/v1/accounting/journals/batches/{batch['id']}/create-missing-ledgers",
            headers=acct_h,
        )
        assert create_res.status_code == 202, create_res.text
        create_body = create_res.json()
        assert create_body["validation_report"]["ledger_creation_status"] == "creating_ledgers"
        assert create_body["validation_report"]["ledger_creation_job_id"] is not None

        # Agent executes CREATE_LEDGER -> synced back -> batch rows re-validated automatically.
        runner.run_once()
        tally_created = {item["name"]: item["parent_name"] for item in state.created_ledgers}
        assert tally_created["Facility Rent Expense"] == "Indirect Expenses"
        assert tally_created["ICICI Corporate Bank"] == "Bank Accounts"

        batches_after = client.get("/api/v1/accounting/journals/batches", headers=acct_h)
        assert batches_after.status_code == 200
        updated = next(b for b in batches_after.json() if b["id"] == batch["id"])
        assert updated["unmapped_rows"] == 0
        assert updated["error_rows"] == 0
        assert updated["status"] == JournalBatchStatus.MAPPED.value
        assert updated["validation_report"]["ledger_creation_status"] == "ready"
        assert all(r["final_ledger"] is not None for r in updated["rows"])

        draft_res = client.post(
            f"/api/v1/accounting/journals/batches/{batch['id']}/generate-drafts",
            headers=acct_h,
            json={},
        )
        assert draft_res.status_code == 200, draft_res.text
        assert draft_res.json()["status"] == JournalBatchStatus.PENDING_REVIEWER.value
        assert len(draft_res.json()["draft_vouchers"]) == 1
