"""End-to-end tests for Tally Prime cloud APIs, voucher validation, and Mock Tally Server."""

from __future__ import annotations

import sys
from collections.abc import Generator
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

# Make tally-agent source and mock Tally server importable for full end-to-end tests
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
    TallyConnectionStatus,
    TallyJobStatus,
    TallyVoucherPostingStatus,
    TallyVoucherType,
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


class FastApiAppTransport(httpx.BaseTransport):
    """Routes httpx requests from FinPilotCloudClient directly into the FastAPI TestClient."""

    def __init__(self, test_client: TestClient) -> None:
        self.test_client = test_client

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        resp = self.test_client.request(
            method=request.method,
            url=request.url.path,
            headers=dict(request.headers),
            content=request.content,
        )
        return httpx.Response(
            status_code=resp.status_code,
            headers=dict(resp.headers),
            content=resp.content,
        )


@pytest.fixture()
def tally_cloud_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[TestClient, Path], None, None]:
    db_file = tmp_path / "tally_integration.db"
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

    with TestClient(app) as client:
        yield client, tmp_path

    app.dependency_overrides.clear()
    get_settings.cache_clear()
    engine.dispose()


def _setup_org_and_connection(
    client: TestClient, *, email: str, org_name: str
) -> tuple[dict[str, str], dict[str, str]]:
    session = _register_verify_login(client, full_name=org_name, email=email)
    user_headers = {"Authorization": f"Bearer {session['access_token']}"}
    org_id = client.post(
        "/api/v1/organizations",
        headers=user_headers,
        json={"name": org_name},
    ).json()["id"]
    org_headers = {**user_headers, "X-Organization-ID": org_id}

    conn_res = client.post(
        "/api/v1/integrations/tally/connections",
        headers=org_headers,
        json={"name": f"{org_name} Tally Prime"},
    )
    assert conn_res.status_code == 201
    created = conn_res.json()
    return org_headers, {
        "connection_id": created["connection"]["id"],
        "agent_token": created["agent_token"],
        "organization_id": org_id,
    }


def _build_runner(
    client: TestClient,
    tmp_path: Path,
    conn_info: dict[str, str],
    tally_url: str,
    *,
    timeout_seconds: float = 1.0,
    max_retries: int = 3,
) -> TallyAgentRunner:
    host_port = tally_url.removeprefix("http://")
    host, port = host_port.split(":")
    settings = AgentSettings(
        finpilot_api_base_url="http://testserver/api/v1",
        finpilot_connection_id=conn_info["connection_id"],
        finpilot_agent_token=SecretStr(conn_info["agent_token"]),
        tally_host=f"http://{host}",
        tally_port=int(port),
        tally_timeout_seconds=timeout_seconds,
        tally_max_retries=max_retries,
        tally_retry_backoff_seconds=0.02,
        execution_log_path=tmp_path / "agent_exec.jsonl",
    )
    return TallyAgentRunner(
        settings=settings,
        cloud_client=FinPilotCloudClient(settings=settings, transport=FastApiAppTransport(client)),
        tally_client=LocalTallyClient(
            base_url=settings.tally_base_url,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            backoff_seconds=0.02,
        ),
    )


def _sync_masters(
    client: TestClient,
    org_headers: dict[str, str],
    runner: TallyAgentRunner,
    connection_id: str,
) -> None:
    job = client.post(
        "/api/v1/integrations/tally/sync-jobs",
        headers=org_headers,
        json={
            "connection_id": connection_id,
            "operation": TallyCommandType.FETCH_CHART_OF_ACCOUNTS.value,
        },
    )
    assert job.status_code == 201
    runner.run_once()


def test_connection_success_failure_company_id_and_master_voucher_reads(
    tally_cloud_env: tuple[TestClient, Path],
) -> None:
    client, tmp_path = tally_cloud_env
    org_headers, conn_info = _setup_org_and_connection(
        client, email="ops@alpha-tally.example", org_name="Alpha Tally Org"
    )
    conn_id = conn_info["connection_id"]

    # 1. Failed connection when Tally port is unreachable
    offline_runner = _build_runner(
        client, tmp_path, conn_info, "http://127.0.0.1:59999", timeout_seconds=0.2, max_retries=1
    )
    offline_runner.run_once()
    conn_state = client.get(
        f"/api/v1/integrations/tally/connections/{conn_id}", headers=org_headers
    )
    assert conn_state.status_code == 200
    assert conn_state.json()["status"] == TallyConnectionStatus.DEGRADED.value

    # 2. Successful connection & company identification against Mock Tally Server
    with MockTallyServer() as server:
        runner = _build_runner(client, tmp_path, conn_info, server.url)
        runner.run_once()
        conn_online = client.get(
            f"/api/v1/integrations/tally/connections/{conn_id}", headers=org_headers
        ).json()
        assert conn_online["status"] == TallyConnectionStatus.ONLINE.value
        assert conn_online["tally_company_name"] == "FinPilot Synthetic Traders Pvt Ltd"
        assert conn_online["tally_company_guid"] == "tally-comp-guid-001"

        # 3. Ledger, group, stock item, and outstanding reads
        for op in (
            TallyCommandType.FETCH_COMPANY_INFO,
            TallyCommandType.FETCH_CHART_OF_ACCOUNTS,
            TallyCommandType.FETCH_LEDGERS,
            TallyCommandType.FETCH_GROUPS,
            TallyCommandType.FETCH_STOCK_ITEMS,
            TallyCommandType.FETCH_OUTSTANDING_RECEIVABLES,
            TallyCommandType.FETCH_OUTSTANDING_PAYABLES,
            TallyCommandType.FETCH_SALES_VOUCHERS,
            TallyCommandType.FETCH_PURCHASE_VOUCHERS,
            TallyCommandType.FETCH_JOURNAL_VOUCHERS,
            TallyCommandType.FETCH_PAYMENT_VOUCHERS,
            TallyCommandType.FETCH_RECEIPT_VOUCHERS,
        ):
            res = client.post(
                "/api/v1/integrations/tally/sync-jobs",
                headers=org_headers,
                json={"connection_id": conn_id, "operation": op.value},
            )
            assert res.status_code == 201
            outcome = runner.run_once()
            assert outcome["job"]["status"] == TallyJobStatus.SUCCEEDED.value

        ledgers = client.get(
            f"/api/v1/integrations/tally/connections/{conn_id}/masters?master_type=ledger",
            headers=org_headers,
        )
        assert ledgers.status_code == 200
        ledger_names = {item["name"] for item in ledgers.json()}
        assert {"Acme Customer Ltd", "Beta Vendor LLP", "Sales Account", "Output CGST"}.issubset(
            ledger_names
        )

        synced_vouchers = client.get(
            f"/api/v1/integrations/tally/vouchers?connection_id={conn_id}&direction=inbound",
            headers=org_headers,
        )
        assert synced_vouchers.status_code == 200
        assert {v["voucher_type"] for v in synced_vouchers.json()} == {
            "Sales",
            "Purchase",
            "Journal",
            "Payment",
            "Receipt",
        }


def test_voucher_creation_approval_enforcement_idempotency_and_duplicates(
    tally_cloud_env: tuple[TestClient, Path],
) -> None:
    client, tmp_path = tally_cloud_env
    org_headers, conn_info = _setup_org_and_connection(
        client, email="ctrl@beta-tally.example", org_name="Beta Tally Org"
    )
    conn_id = conn_info["connection_id"]

    with MockTallyServer() as server:
        runner = _build_runner(client, tmp_path, conn_info, server.url)
        _sync_masters(client, org_headers, runner, conn_id)

        # 1. Approval enforcement: create pending_approval Sales voucher with GST
        draft = client.post(
            "/api/v1/integrations/tally/vouchers",
            headers=org_headers,
            json={
                "connection_id": conn_id,
                "voucher_type": TallyVoucherType.SALES.value,
                "external_reference": "INV-2026-001",
                "voucher_date": date.today().isoformat(),
                "party_ledger_name": "Acme Customer Ltd",
                "narration": "GST sales invoice",
                "total_amount": "1180.00",
                "gst_applicable": True,
                "party_gstin": "27AAACA1234A1Z5",
                "place_of_supply": "Maharashtra",
                "cgst_amount": "90.00",
                "sgst_amount": "90.00",
                "igst_amount": "0.00",
                "entries": [
                    {"ledger_name": "Acme Customer Ltd", "amount": "1180.00", "is_debit": True},
                    {"ledger_name": "Sales Account", "amount": "1000.00", "is_debit": False},
                    {"ledger_name": "Output CGST", "amount": "90.00", "is_debit": False},
                    {"ledger_name": "Output SGST", "amount": "90.00", "is_debit": False},
                ],
            },
        )
        assert draft.status_code == 201, draft.text
        voucher_id = draft.json()["id"]
        approval_id = draft.json()["approval_request_id"]
        assert draft.json()["posting_status"] == TallyVoucherPostingStatus.PENDING_APPROVAL.value

        # Attempt to queue WITHOUT approval must fail with 403 Forbidden
        blocked_queue = client.post(
            f"/api/v1/integrations/tally/vouchers/{voucher_id}/queue-post",
            headers={**org_headers, "Idempotency-Key": "idem-post-1"},
            json={"approval_request_id": approval_id},
        )
        assert blocked_queue.status_code == 403

        # Approve voucher explicitly
        approve_res = client.post(
            f"/api/v1/integrations/tally/vouchers/{voucher_id}/approval",
            headers=org_headers,
            json={"approve": True, "notes": "Verified against invoice PDF"},
        )
        assert approve_res.status_code == 200
        assert approve_res.json()["posting_status"] == TallyVoucherPostingStatus.APPROVED.value

        # Queue approved voucher with Idempotency-Key; replay returns identical job
        q1 = client.post(
            f"/api/v1/integrations/tally/vouchers/{voucher_id}/queue-post",
            headers={**org_headers, "Idempotency-Key": "idem-post-1"},
            json={"approval_request_id": approval_id},
        )
        q2 = client.post(
            f"/api/v1/integrations/tally/vouchers/{voucher_id}/queue-post",
            headers={**org_headers, "Idempotency-Key": "idem-post-1"},
            json={"approval_request_id": approval_id},
        )
        assert q1.status_code == 201
        assert q2.status_code == 201
        assert q1.json()["id"] == q2.json()["id"]

        # Agent executes approved job against Mock Tally Server
        outcome = runner.run_once()
        assert outcome["job"]["status"] == TallyJobStatus.SUCCEEDED.value
        assert len(server.state.imported_vouchers) == 1

        # Verify voucher record transitioned to POSTED with Tally GUID
        vouchers = client.get(
            f"/api/v1/integrations/tally/vouchers?connection_id={conn_id}&direction=outbound",
            headers=org_headers,
        ).json()
        assert vouchers[0]["posting_status"] == TallyVoucherPostingStatus.POSTED.value
        assert vouchers[0]["tally_guid"] is not None

        # Duplicate external reference must be rejected with 409 Conflict
        dup = client.post(
            "/api/v1/integrations/tally/vouchers",
            headers=org_headers,
            json={
                "connection_id": conn_id,
                "voucher_type": TallyVoucherType.SALES.value,
                "external_reference": "INV-2026-001",
                "voucher_date": date.today().isoformat(),
                "total_amount": "500.00",
                "entries": [
                    {"ledger_name": "Acme Customer Ltd", "amount": "500.00", "is_debit": True},
                    {"ledger_name": "Sales Account", "amount": "500.00", "is_debit": False},
                ],
            },
        )
        assert dup.status_code == 409


@pytest.mark.parametrize(
    "voucher_type",
    [
        TallyVoucherType.PURCHASE,
        TallyVoucherType.JOURNAL,
        TallyVoucherType.PAYMENT,
        TallyVoucherType.RECEIPT,
        TallyVoucherType.CREDIT_NOTE,
        TallyVoucherType.DEBIT_NOTE,
    ],
)
def test_all_remaining_write_voucher_types_post_end_to_end(
    tally_cloud_env: tuple[TestClient, Path],
    voucher_type: TallyVoucherType,
) -> None:
    client, tmp_path = tally_cloud_env
    org_headers, conn_info = _setup_org_and_connection(
        client,
        email=f"writer-{voucher_type.name.lower()}@finpilot.example",
        org_name=f"Org {voucher_type.name}",
    )
    conn_id = conn_info["connection_id"]

    with MockTallyServer() as server:
        runner = _build_runner(client, tmp_path, conn_info, server.url)
        _sync_masters(client, org_headers, runner, conn_id)

        draft = client.post(
            "/api/v1/integrations/tally/vouchers",
            headers=org_headers,
            json={
                "connection_id": conn_id,
                "voucher_type": voucher_type.value,
                "external_reference": f"REF-{voucher_type.name}-01",
                "voucher_date": date.today().isoformat(),
                "total_amount": "250.00",
                "entries": [
                    {"ledger_name": "HDFC Bank", "amount": "250.00", "is_debit": True},
                    {"ledger_name": "Sales Account", "amount": "250.00", "is_debit": False},
                ],
            },
        )
        assert draft.status_code == 201
        v_id = draft.json()["id"]
        app_id = draft.json()["approval_request_id"]
        assert (
            client.post(
                f"/api/v1/integrations/tally/vouchers/{v_id}/approval",
                headers=org_headers,
                json={"approve": True},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/integrations/tally/vouchers/{v_id}/queue-post",
                headers={**org_headers, "Idempotency-Key": f"idem-{voucher_type.name}"},
                json={"approval_request_id": app_id},
            ).status_code
            == 201
        )
        res = runner.run_once()
        assert res["job"]["status"] == TallyJobStatus.SUCCEEDED.value


def test_invalid_voucher_rejection_retry_interruption_and_cross_tenant_isolation(
    tally_cloud_env: tuple[TestClient, Path],
) -> None:
    client, tmp_path = tally_cloud_env
    headers_a, conn_a = _setup_org_and_connection(
        client, email="a@tenant-tally.example", org_name="Tenant A"
    )
    headers_b, conn_b = _setup_org_and_connection(
        client, email="b@tenant-tally.example", org_name="Tenant B"
    )

    state = MockTallyState(fail_next_n_requests=1)
    with MockTallyServer(state) as server:
        runner_a = _build_runner(client, tmp_path, conn_a, server.url, max_retries=3)
        # First request hits 503 inside identify_company -> retry succeeds
        _sync_masters(client, headers_a, runner_a, conn_a["connection_id"])
        assert state.request_count >= 3

        # 1. Invalid voucher cases: missing ledger, unbalanced, invalid GST, bad date
        invalid_payloads = [
            # Unknown ledger
            {
                "connection_id": conn_a["connection_id"],
                "voucher_type": "Sales",
                "external_reference": "BAD-LEDGER",
                "voucher_date": date.today().isoformat(),
                "total_amount": "100.00",
                "entries": [
                    {"ledger_name": "NonExistent Ledger", "amount": "100.00", "is_debit": True},
                    {"ledger_name": "Sales Account", "amount": "100.00", "is_debit": False},
                ],
            },
            # Unbalanced debit/credit
            {
                "connection_id": conn_a["connection_id"],
                "voucher_type": "Journal",
                "external_reference": "BAD-BALANCE",
                "voucher_date": date.today().isoformat(),
                "total_amount": "100.00",
                "entries": [
                    {"ledger_name": "HDFC Bank", "amount": "100.00", "is_debit": True},
                    {"ledger_name": "Sales Account", "amount": "90.00", "is_debit": False},
                ],
            },
            # Invalid GSTIN + mismatched CGST/SGST
            {
                "connection_id": conn_a["connection_id"],
                "voucher_type": "Sales",
                "external_reference": "BAD-GST",
                "voucher_date": date.today().isoformat(),
                "total_amount": "118.00",
                "gst_applicable": True,
                "party_gstin": "INVALIDGST",
                "place_of_supply": "Maharashtra",
                "cgst_amount": "10.00",
                "sgst_amount": "8.00",
                "igst_amount": "0.00",
                "entries": [
                    {"ledger_name": "Acme Customer Ltd", "amount": "118.00", "is_debit": True},
                    {"ledger_name": "Sales Account", "amount": "118.00", "is_debit": False},
                ],
            },
            # Date too far in future
            {
                "connection_id": conn_a["connection_id"],
                "voucher_type": "Receipt",
                "external_reference": "BAD-DATE",
                "voucher_date": (date.today() + timedelta(days=90)).isoformat(),
                "total_amount": "100.00",
                "entries": [
                    {"ledger_name": "HDFC Bank", "amount": "100.00", "is_debit": True},
                    {"ledger_name": "Acme Customer Ltd", "amount": "100.00", "is_debit": False},
                ],
            },
        ]
        for bad in invalid_payloads:
            resp = client.post("/api/v1/integrations/tally/vouchers", headers=headers_a, json=bad)
            assert resp.status_code == 422, resp.text
            assert resp.json()["code"] == "VOUCHER_VALIDATION_FAILED"

        # 2. Connection interruption during job execution records failed job & log cleanly
        job_res = client.post(
            "/api/v1/integrations/tally/sync-jobs",
            headers=headers_a,
            json={
                "connection_id": conn_a["connection_id"],
                "operation": TallyCommandType.FETCH_LEDGERS.value,
            },
        )
        assert job_res.status_code == 201
        # Simulate total connection loss by pointing runner to closed port with max_retries=2
        broken_runner = _build_runner(
            client, tmp_path, conn_a, "http://127.0.0.1:59998", timeout_seconds=0.15, max_retries=2
        )
        broken_outcome = broken_runner.run_once()
        assert broken_outcome["job"]["status"] == TallyJobStatus.FAILED.value
        assert broken_outcome["job"]["attempts"] == 2

        logs = client.get(
            f"/api/v1/integrations/tally/connections/{conn_a['connection_id']}/logs",
            headers=headers_a,
        )
        assert logs.status_code == 200
        assert any(entry["level"] == "ERROR" for entry in logs.json())

        # 3. Cross-tenant isolation: Tenant B cannot access Tenant A's connection, masters, or logs
        assert (
            client.get(
                f"/api/v1/integrations/tally/connections/{conn_a['connection_id']}",
                headers=headers_b,
            ).status_code
            == 404
        )
        assert (
            client.get(
                f"/api/v1/integrations/tally/connections/{conn_a['connection_id']}/masters",
                headers=headers_b,
            ).status_code
            == 404
        )
        assert (
            client.get(
                f"/api/v1/integrations/tally/connections/{conn_b['connection_id']}/masters",
                headers=headers_b,
            ).json()
            == []
        )


def test_tally_xml_control_chars_and_invoice_daybook_billfixed_parsing() -> None:
    from app.modules.integrations.tally.xml_codec import parse_tally_read_xml

    coa_xml = (
        "<ENVELOPE><BODY><DATA><TALLYMESSAGE>"
        '<GROUP NAME="&#4; Primary"><NAME>&#4; Primary</NAME><PARENT/></GROUP>'
        '<LEDGER NAME="Cash"><NAME>Cash</NAME><PARENT>Cash-in-Hand</PARENT>'
        "<OPENINGBALANCE></OPENINGBALANCE></LEDGER>"
        "</TALLYMESSAGE></DATA></BODY></ENVELOPE>"
    )
    coa = parse_tally_read_xml(TallyCommandType.FETCH_CHART_OF_ACCOUNTS, coa_xml)
    assert any(lg["name"] == "Cash" and lg["opening_balance"] == "0" for lg in coa["ledgers"])

    daybook_xml = (
        "<ENVELOPE><BODY><DATA><TALLYMESSAGE>"
        '<VOUCHER VCHTYPE="Sales">'
        "<DATE>20261101</DATE><VOUCHERTYPENAME>Sales</VOUCHERTYPENAME>"
        "<REFERENCE>INV/26-27/1001</REFERENCE>"
        "<LEDGERENTRIES.LIST><LEDGERNAME>APEX TECH</LEDGERNAME>"
        "<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>-204140.00</AMOUNT>"
        "</LEDGERENTRIES.LIST>"
        "</VOUCHER>"
        "</TALLYMESSAGE></DATA></BODY></ENVELOPE>"
    )
    db_res = parse_tally_read_xml(TallyCommandType.FETCH_SALES_VOUCHERS, daybook_xml)
    assert len(db_res["vouchers"]) == 1
    assert db_res["vouchers"][0]["entries"][0]["ledger_name"] == "APEX TECH"
    assert db_res["vouchers"][0]["entries"][0]["amount"] == "204140.00"

    bills_xml = (
        "<ENVELOPE>"
        "<BILLFIXED><BILLDATE>1-Nov-26</BILLDATE><BILLREF>INV/26-27/1001</BILLREF>"
        "<BILLPARTY>APEX TECH SOLUTIONS INDIA LTD</BILLPARTY></BILLFIXED>"
        "<BILLCL>-204140.00</BILLCL><BILLDUE>1-Nov-26</BILLDUE>"
        "</ENVELOPE>"
    )
    bills_res = parse_tally_read_xml(TallyCommandType.FETCH_OUTSTANDING_RECEIVABLES, bills_xml)
    assert len(bills_res["bills"]) == 1
    assert bills_res["bills"][0]["bill_ref"] == "INV/26-27/1001"
    assert bills_res["bills"][0]["pending_amount"] == "204140.00"
