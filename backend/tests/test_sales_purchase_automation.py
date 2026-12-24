"""End-to-end tests for Sales & Purchase Automation with Documents, Tally, and Approvals."""

from __future__ import annotations

import base64
import sys
from collections.abc import Generator
from datetime import date
from pathlib import Path

import httpx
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
from app.modules.accounting.models import (  # noqa: E402
    AccountingInterpretation,
    IngestionChannelType,
    TradeTransactionStatus,
)
from app.modules.authentication.supabase_client import (  # noqa: E402
    SupabaseAuthClient,
    get_supabase_auth_client,
)
from app.modules.documents.models import DocumentType  # noqa: E402
from app.modules.documents.router import get_ocr_engine  # noqa: E402
from app.modules.integrations.models import TallyCommandType  # noqa: E402
from mock_tally_server import MockTallyServer, MockTallyState  # noqa: E402
from tally_agent.agent import TallyAgentRunner  # noqa: E402
from tally_agent.cloud_client import FinPilotCloudClient  # noqa: E402
from tally_agent.config import AgentSettings  # noqa: E402
from tally_agent.tally_client import LocalTallyClient  # noqa: E402

from tests.synthetic_docs import _build_invoice_text, _render_text_to_pdf_bytes  # noqa: E402
from tests.test_auth_rbac_multitenant import (  # noqa: E402
    TEST_JWT_SECRET,
    InMemoryGoTrueTransport,
    _register_verify_login,
)
from tests.test_document_intelligence import SyntheticOCREngine  # noqa: E402


class _FastApiAppTransport(httpx.BaseTransport):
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
def auto_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[TestClient, Path], None, None]:
    db_file = tmp_path / "sales_purchase.db"
    storage_dir = tmp_path / "doc_store"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)

    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon-key-test")
    monkeypatch.setenv("SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.setenv("DOCUMENT_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("LLM_PROVIDER", "deterministic")
    get_settings.cache_clear()

    gotrue = InMemoryGoTrueTransport()
    test_settings = Settings(
        environment="test",
        supabase_url="https://example.supabase.co",
        supabase_anon_key="anon-key-test",
        supabase_jwt_secret=TEST_JWT_SECRET,
        document_storage_dir=str(storage_dir),
        llm_provider="deterministic",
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


def _bootstrap_org_team_and_tally(
    client: TestClient, tmp_path: Path, tally_url: str
) -> tuple[dict[str, dict[str, str]], str, TallyAgentRunner]:
    owner = _register_verify_login(client, full_name="Owner", email="owner@trade.example")
    owner_h = {"Authorization": f"Bearer {owner['access_token']}"}
    org_id = client.post(
        "/api/v1/organizations", headers=owner_h, json={"name": "Trade Auto Org"}
    ).json()["id"]
    owner_org_h = {**owner_h, "X-Organization-ID": org_id}

    headers_by_role: dict[str, dict[str, str]] = {"owner": owner_org_h}
    for role in ("accountant", "reviewer", "checker", "read_only"):
        email = f"{role}@trade.example"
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

    conn_created = client.post(
        "/api/v1/integrations/tally/connections",
        headers=owner_org_h,
        json={"name": "Primary Tally"},
    ).json()
    conn_id = conn_created["connection"]["id"]

    host, port = tally_url.removeprefix("http://").split(":")
    settings = AgentSettings(
        finpilot_api_base_url="http://testserver/api/v1",
        finpilot_connection_id=conn_id,
        finpilot_agent_token=SecretStr(conn_created["agent_token"]),
        tally_host=f"http://{host}",
        tally_port=int(port),
        tally_timeout_seconds=1.0,
        tally_max_retries=2,
        tally_retry_backoff_seconds=0.02,
        execution_log_path=tmp_path / "trade_agent.jsonl",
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

    # Sync ledgers & stock items from Mock Tally Server
    sync_job = client.post(
        "/api/v1/integrations/tally/sync-jobs",
        headers=owner_org_h,
        json={
            "connection_id": conn_id,
            "operation": TallyCommandType.FETCH_CHART_OF_ACCOUNTS.value,
        },
    )
    assert sync_job.status_code == 201
    runner.run_once()
    return headers_by_role, conn_id, runner


def test_sales_purchase_notes_orders_eway_and_channels_end_to_end(
    auto_env: tuple[TestClient, Path],
) -> None:
    client, tmp_path = auto_env

    with MockTallyServer() as server:
        roles, conn_id, runner = _bootstrap_org_team_and_tally(client, tmp_path, server.url)
        owner_h = roles["owner"]
        acct_h = roles["accountant"]
        rev_h = roles["reviewer"]
        chk_h = roles["checker"]
        ro_h = roles["read_only"]

        # Configure Email and WhatsApp Business ingestion channels
        assert (
            client.put(
                "/api/v1/accounting/automation/channels",
                headers=owner_h,
                json={
                    "channel_type": "email",
                    "is_enabled": True,
                    "inbox_address": "ap@trade.example",
                    "webhook_secret": "email-secret-123",
                    "allowed_senders": ["vendor@beta.example"],
                },
            ).status_code
            == 200
        )
        assert (
            client.put(
                "/api/v1/accounting/automation/channels",
                headers=owner_h,
                json={
                    "channel_type": "whatsapp_business",
                    "is_enabled": True,
                    "whatsapp_phone_number_id": "wa-1001",
                    "webhook_secret": "wa-secret-456",
                    "allowed_senders": ["+919876543210"],
                },
            ).status_code
            == 200
        )

        # 1. Sales Invoice via Upload -> Party/Stock match -> Reviewer -> Checker -> Posted to Tally
        sales_pdf = _render_text_to_pdf_bytes(
            _build_invoice_text(
                header="TAX INVOICE / SALES INVOICE",
                doc_no="SINV-AUTO-01",
                doc_date=date.today().isoformat(),
                due_date=date.today().isoformat(),
                supplier_name="My Company Pvt Ltd",
                customer_name="Acme Customer Ltd",
                gstin="27AAACA1234A1Z5",
                pan="AAACA1234A",
                billing_addr="Maharashtra",
                shipping_addr="Maharashtra",
                items=[("Industrial Widget A", "848180", "2", "500.00", "1000.00")],
                taxable="1000.00",
                cgst="90.00",
                sgst="90.00",
                total="1180.00",
            )
        )
        sales_tx = client.post(
            "/api/v1/accounting/automation/upload",
            headers=acct_h,
            files={"file": ("sales_01.pdf", sales_pdf, "application/pdf")},
        )
        assert sales_tx.status_code == 201, sales_tx.text
        s_body = sales_tx.json()
        assert s_body["original_document_type"] == DocumentType.SALES_INVOICE.value
        assert s_body["accounting_interpretation"] == AccountingInterpretation.LEDGER_VOUCHER.value
        assert s_body["matched_party_ledger"] == "Acme Customer Ltd"
        assert s_body["matched_stock_items"][0]["matched_stock_item"] == "Industrial Widget A"
        assert s_body["suggested_base_ledger"] == "Sales Account"
        assert s_body["status"] == TradeTransactionStatus.PENDING_REVIEWER.value

        # Self-approval & unauthorized approval checks
        assert (
            client.post(
                f"/api/v1/accounting/automation/transactions/{s_body['id']}/reviewer-approve",
                headers=acct_h,
                json={},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/accounting/automation/transactions/{s_body['id']}/checker-approve",
                headers=ro_h,
                json={},
            ).status_code
            == 403
        )

        # Reviewer -> Checker -> Tally agent execution
        r_ok = client.post(
            f"/api/v1/accounting/automation/transactions/{s_body['id']}/reviewer-approve",
            headers=rev_h,
            json={"comment": "Reviewed OK"},
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["status"] == TradeTransactionStatus.PENDING_CHECKER.value

        c_ok = client.post(
            f"/api/v1/accounting/automation/transactions/{s_body['id']}/checker-approve",
            headers={**chk_h, "Idempotency-Key": "chk-sales-01"},
            json={"comment": "Approved for Tally"},
        )
        assert c_ok.status_code == 200
        runner.run_once()

        posted_tx = client.get(
            f"/api/v1/accounting/automation/transactions/{s_body['id']}", headers=acct_h
        ).json()
        assert posted_tx["status"] == TradeTransactionStatus.POSTED.value
        assert posted_tx["posting_result"]["tally_guid"] is not None

        # 2. Purchase Invoice via Email Ingestion (bad secret blocked; valid secret works)
        pur_pdf = _render_text_to_pdf_bytes(
            _build_invoice_text(
                header="PURCHASE INVOICE",
                doc_no="PINV-EMAIL-02",
                doc_date=date.today().isoformat(),
                due_date=date.today().isoformat(),
                supplier_name="Beta Vendor LLP",
                customer_name="My Company Pvt Ltd",
                gstin="29AAACB5678B1Z2",
                pan="AAACB5678B",
                billing_addr="Karnataka",
                shipping_addr="Karnataka",
                items=[("Copper Busbar B", "740710", "4", "500.00", "2000.00")],
                taxable="2000.00",
                cgst="180.00",
                sgst="180.00",
                total="2360.00",
            )
        )
        bad_secret = client.post(
            "/api/v1/accounting/automation/ingest/email",
            headers={**acct_h, "X-Ingestion-Secret": "wrong"},
            json={
                "sender_email": "vendor@beta.example",
                "filename": "pur_email.pdf",
                "attachment_base64": base64.b64encode(pur_pdf).decode("ascii"),
            },
        )
        assert bad_secret.status_code == 403

        pur_tx = client.post(
            "/api/v1/accounting/automation/ingest/email",
            headers={**acct_h, "X-Ingestion-Secret": "email-secret-123"},
            json={
                "sender_email": "vendor@beta.example",
                "filename": "pur_email.pdf",
                "attachment_base64": base64.b64encode(pur_pdf).decode("ascii"),
            },
        )
        assert pur_tx.status_code == 201, pur_tx.text
        p_body = pur_tx.json()
        assert p_body["channel"] == IngestionChannelType.EMAIL.value
        assert p_body["original_document_type"] == DocumentType.PURCHASE_INVOICE.value
        assert p_body["matched_party_ledger"] == "Beta Vendor LLP"
        assert (
            client.post(
                f"/api/v1/accounting/automation/transactions/{p_body['id']}/reviewer-approve",
                headers=rev_h,
                json={},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/accounting/automation/transactions/{p_body['id']}/checker-approve",
                headers={**chk_h, "Idempotency-Key": "chk-pur-02"},
                json={},
            ).status_code
            == 200
        )
        runner.run_once()
        assert (
            client.get(
                f"/api/v1/accounting/automation/transactions/{p_body['id']}", headers=acct_h
            ).json()["status"]
            == TradeTransactionStatus.POSTED.value
        )

        # 3. Purchase Order (upload) -> Order Record, NO Tally voucher created
        po_pdf = _render_text_to_pdf_bytes(
            _build_invoice_text(
                header="PURCHASE ORDER",
                doc_no="PO-AUTO-03",
                doc_date=date.today().isoformat(),
                due_date=date.today().isoformat(),
                supplier_name="Beta Vendor LLP",
                customer_name="My Company Pvt Ltd",
                gstin="29AAACB5678B1Z2",
                pan="AAACB5678B",
                billing_addr="Karnataka",
                shipping_addr="Karnataka",
                items=[("Industrial Widget A", "848180", "5", "500.00", "2500.00")],
                taxable="2500.00",
                total="2500.00",
            )
        )
        po_res = client.post(
            "/api/v1/accounting/automation/upload",
            headers=acct_h,
            files={"file": ("po_03.pdf", po_pdf, "application/pdf")},
        )
        assert po_res.status_code == 201
        assert po_res.json()["original_document_type"] == DocumentType.PURCHASE_ORDER.value
        assert (
            po_res.json()["accounting_interpretation"]
            == AccountingInterpretation.ORDER_RECORD.value
        )
        assert po_res.json()["tally_voucher_id"] is None
        assert po_res.json()["order_record"]["order_number"] == "PO-AUTO-03"

        # 4. Sales Order via WhatsApp Business Ingestion -> Order Record, NO Tally voucher
        so_pdf = _render_text_to_pdf_bytes(
            _build_invoice_text(
                header="SALES ORDER",
                doc_no="SO-WA-04",
                doc_date=date.today().isoformat(),
                due_date=date.today().isoformat(),
                supplier_name="My Company Pvt Ltd",
                customer_name="Acme Customer Ltd",
                gstin="27AAACA1234A1Z5",
                pan="AAACA1234A",
                billing_addr="Maharashtra",
                shipping_addr="Maharashtra",
                items=[("Copper Busbar B", "740710", "3", "500.00", "1500.00")],
                taxable="1500.00",
                total="1500.00",
            )
        )
        so_res = client.post(
            "/api/v1/accounting/automation/ingest/whatsapp",
            headers={**acct_h, "X-Ingestion-Secret": "wa-secret-456"},
            json={
                "from_phone": "+919876543210",
                "filename": "so_wa.pdf",
                "content_type": "application/pdf",
                "media_base64": base64.b64encode(so_pdf).decode("ascii"),
            },
        )
        assert so_res.status_code == 201
        assert so_res.json()["channel"] == IngestionChannelType.WHATSAPP_BUSINESS.value
        assert so_res.json()["original_document_type"] == DocumentType.SALES_ORDER.value
        assert (
            so_res.json()["accounting_interpretation"]
            == AccountingInterpretation.ORDER_RECORD.value
        )
        assert so_res.json()["tally_voucher_id"] is None

        # 5 & 6. Debit Note and Credit Note processing -> Tally vouchers posted
        for hdr, dno, party_sup, party_cust, gstin, pan, expected_dt in (
            (
                "DEBIT NOTE",
                "DN-AUTO-05",
                "Beta Vendor LLP",
                "My Company Pvt Ltd",
                "29AAACB5678B1Z2",
                "AAACB5678B",
                DocumentType.DEBIT_NOTE,
            ),
            (
                "CREDIT NOTE",
                "CN-AUTO-06",
                "My Company Pvt Ltd",
                "Acme Customer Ltd",
                "27AAACA1234A1Z5",
                "AAACA1234A",
                DocumentType.CREDIT_NOTE,
            ),
        ):
            note_pdf = _render_text_to_pdf_bytes(
                _build_invoice_text(
                    header=hdr,
                    doc_no=dno,
                    doc_date=date.today().isoformat(),
                    due_date=date.today().isoformat(),
                    supplier_name=party_sup,
                    customer_name=party_cust,
                    gstin=gstin,
                    pan=pan,
                    billing_addr="Mumbai",
                    shipping_addr="Mumbai",
                    items=[("Industrial Widget A", "848180", "1", "400.00", "400.00")],
                    taxable="400.00",
                    total="400.00",
                )
            )
            note_res = client.post(
                "/api/v1/accounting/automation/upload",
                headers=acct_h,
                files={"file": (f"{dno}.pdf", note_pdf, "application/pdf")},
            )
            assert note_res.status_code == 201
            assert note_res.json()["original_document_type"] == expected_dt.value
            tid = note_res.json()["id"]
            assert (
                client.post(
                    f"/api/v1/accounting/automation/transactions/{tid}/reviewer-approve",
                    headers=rev_h,
                    json={},
                ).status_code
                == 200
            )
            assert (
                client.post(
                    f"/api/v1/accounting/automation/transactions/{tid}/checker-approve",
                    headers={**chk_h, "Idempotency-Key": f"chk-{dno}"},
                    json={},
                ).status_code
                == 200
            )
            runner.run_once()
            assert (
                client.get(
                    f"/api/v1/accounting/automation/transactions/{tid}", headers=acct_h
                ).json()["status"]
                == TradeTransactionStatus.POSTED.value
            )

        # 7. E-Way Bill linking -> links to SINV-AUTO-01, NO voucher created
        ewb_pdf = _render_text_to_pdf_bytes(
            _build_invoice_text(
                header="E-WAY BILL",
                doc_no="EWB-99001122",
                doc_date=date.today().isoformat(),
                due_date=date.today().isoformat(),
                supplier_name="My Company Pvt Ltd",
                customer_name="Acme Customer Ltd",
                gstin="27AAACA1234A1Z5",
                pan="AAACA1234A",
                billing_addr="Mumbai",
                shipping_addr="Pune",
                items=[("Industrial Widget A", "848180", "2", "500.00", "1000.00")],
                taxable="1000.00",
                total="1180.00",
                extra_lines=[
                    "Transporter ID: 27AAACT1234A1Z1",
                    "Vehicle No: MH12XY9988",
                    "Linked Invoice: SINV-AUTO-01",
                ],
            )
        )
        ewb_res = client.post(
            "/api/v1/accounting/automation/upload",
            headers=acct_h,
            files={"file": ("ewb.pdf", ewb_pdf, "application/pdf")},
        )
        assert ewb_res.status_code == 201
        eb = ewb_res.json()
        assert (
            eb["accounting_interpretation"]
            == AccountingInterpretation.TRANSPORT_COMPLIANCE_ATTACHMENT.value
        )
        assert eb["tally_voucher_id"] is None
        assert eb["eway_bill"]["link_status"] == "linked"
        assert eb["eway_bill"]["linked_trade_transaction_id"] == s_body["id"]

        # 8. Duplicate Invoice Detection -> flags needs_mapping, does NOT create voucher
        dup_res = client.post(
            "/api/v1/accounting/automation/upload",
            headers=acct_h,
            files={"file": ("sales_01_dup.pdf", sales_pdf, "application/pdf")},
        )
        assert dup_res.status_code == 201
        assert dup_res.json()["status"] == TradeTransactionStatus.NEEDS_MAPPING.value
        assert dup_res.json()["tally_voucher_id"] is None
        assert any(w["code"] == "DUPLICATE_DOCUMENT" for w in dup_res.json()["validation_warnings"])


def test_unknown_party_unknown_ledger_and_voucher_posting_failure(
    auto_env: tuple[TestClient, Path],
) -> None:
    client, tmp_path = auto_env
    state = MockTallyState()

    with MockTallyServer(state) as server:
        roles, _, runner = _bootstrap_org_team_and_tally(client, tmp_path, server.url)
        acct_h = roles["accountant"]
        rev_h = roles["reviewer"]
        chk_h = roles["checker"]

        # 9. Unknown Party handling -> needs_mapping -> resolved via PATCH /mapping
        unknown_party_pdf = _render_text_to_pdf_bytes(
            _build_invoice_text(
                header="PURCHASE INVOICE",
                doc_no="PINV-UNK-PARTY-01",
                doc_date=date.today().isoformat(),
                due_date=date.today().isoformat(),
                supplier_name="Mystery Unsynced Supplier Pvt Ltd",
                customer_name="My Company Pvt Ltd",
                gstin="27AAACM9999M1Z1",
                pan="AAACM9999M",
                billing_addr="Mumbai",
                shipping_addr="Mumbai",
                items=[("Industrial Widget A", "848180", "1", "1000.00", "1000.00")],
                taxable="1000.00",
                total="1000.00",
            )
        )
        unk_party_res = client.post(
            "/api/v1/accounting/automation/upload",
            headers=acct_h,
            files={"file": ("unk_party.pdf", unknown_party_pdf, "application/pdf")},
        )
        assert unk_party_res.status_code == 201
        up_body = unk_party_res.json()
        assert up_body["party_match_status"] == "unknown_party"
        assert up_body["status"] == TradeTransactionStatus.NEEDS_MAPPING.value
        assert any(w["code"] == "UNKNOWN_PARTY_LEDGER" for w in up_body["validation_warnings"])

        # Attempting to map to non-existent Tally ledger fails 422
        bad_map = client.patch(
            f"/api/v1/accounting/automation/transactions/{up_body['id']}/mapping",
            headers=acct_h,
            json={
                "matched_party_ledger": "Does Not Exist",
                "suggested_base_ledger": "Purchase Account",
            },
        )
        assert bad_map.status_code == 422

        # Valid manual mapping resolves and routes to pending_reviewer
        good_map = client.patch(
            f"/api/v1/accounting/automation/transactions/{up_body['id']}/mapping",
            headers=acct_h,
            json={
                "matched_party_ledger": "Beta Vendor LLP",
                "suggested_base_ledger": "Purchase Account",
            },
        )
        assert good_map.status_code == 200
        assert good_map.json()["status"] == TradeTransactionStatus.PENDING_REVIEWER.value

        # 10. Unknown Tax Ledger (Input IGST missing in Mock Tally) -> UNKNOWN_TAX_LEDGER
        unknown_ledger_pdf = _render_text_to_pdf_bytes(
            _build_invoice_text(
                header="PURCHASE INVOICE",
                doc_no="PINV-UNK-LEDGER-02",
                doc_date=date.today().isoformat(),
                due_date=date.today().isoformat(),
                supplier_name="Beta Vendor LLP",
                customer_name="My Company Pvt Ltd",
                gstin="29AAACB5678B1Z2",
                pan="AAACB5678B",
                billing_addr="Karnataka",
                shipping_addr="Maharashtra",
                items=[("Copper Busbar B", "740710", "1", "1000.00", "1000.00")],
                taxable="1000.00",
                igst="180.00",
                total="1180.00",
            )
        )
        unk_ledger_res = client.post(
            "/api/v1/accounting/automation/upload",
            headers=acct_h,
            files={"file": ("unk_ledger.pdf", unknown_ledger_pdf, "application/pdf")},
        )
        assert unk_ledger_res.status_code == 201
        ul_body = unk_ledger_res.json()
        assert ul_body["ledger_mapping_status"] == "unknown_ledger"
        assert ul_body["status"] == TradeTransactionStatus.NEEDS_MAPPING.value
        assert any(w["code"] == "UNKNOWN_TAX_LEDGER" for w in ul_body["validation_warnings"])

        # 11. Voucher Posting Failure: approve good_map tx, inject duplicate ref in Mock Tally
        tx_id = good_map.json()["id"]
        state.seen_references.add("PINV-UNK-PARTY-01")
        assert (
            client.post(
                f"/api/v1/accounting/automation/transactions/{tx_id}/reviewer-approve",
                headers=rev_h,
                json={},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/accounting/automation/transactions/{tx_id}/checker-approve",
                headers={**chk_h, "Idempotency-Key": "chk-fail-tally"},
                json={},
            ).status_code
            == 200
        )
        runner.run_once()

        failed_tx = client.get(
            f"/api/v1/accounting/automation/transactions/{tx_id}", headers=acct_h
        ).json()
        assert failed_tx["status"] == TradeTransactionStatus.FAILED.value
        assert failed_tx["posting_result"]["status"] == "failed"

        # 12. Document uploaded in /documents can be routed idempotently to Sales/Tally automation
        doc_tab_pdf = _render_text_to_pdf_bytes(
            _build_invoice_text(
                header="TAX INVOICE / SALES INVOICE",
                doc_no="SINV-FROM-DOCS-12",
                doc_date=date.today().isoformat(),
                due_date=date.today().isoformat(),
                supplier_name="My Company Pvt Ltd",
                customer_name="Acme Customer Ltd",
                gstin="27AAACA1234A1Z5",
                pan="AAACA1234A",
                billing_addr="Maharashtra",
                shipping_addr="Maharashtra",
                items=[("Widget", "848180", "1", "500.00", "500.00")],
                taxable="500.00",
                cgst="45.00",
                sgst="45.00",
                total="590.00",
            )
        )
        direct_doc_res = client.post(
            "/api/v1/documents/upload",
            headers=acct_h,
            files={"file": ("from_docs_tab.pdf", doc_tab_pdf, "application/pdf")},
        )
        assert direct_doc_res.status_code == 201, direct_doc_res.text
        doc_tab_id = direct_doc_res.json()["id"]
        routed = client.post(
            f"/api/v1/accounting/automation/from-document/{doc_tab_id}",
            headers=acct_h,
        )
        assert routed.status_code == 201, routed.text
        routed_body = routed.json()
        assert routed_body["source_document_id"] == doc_tab_id
        assert routed_body["matched_party_ledger"] == "Acme Customer Ltd"
        assert routed_body["status"] == TradeTransactionStatus.PENDING_REVIEWER.value

        # Calling from-document again returns the exact same TradeTransaction idempotently
        routed_again = client.post(
            f"/api/v1/accounting/automation/from-document/{doc_tab_id}",
            headers=acct_h,
        )
        assert routed_again.status_code == 201
        assert routed_again.json()["id"] == routed_body["id"]

        # 13. Auto-create missing party/base/tax ledgers in Mock Tally & auto-rematch to Reviewer
        fresh_state = MockTallyState(company_name="Empty Tally Co Pvt Ltd")
        with MockTallyServer(fresh_state) as empty_tally:
            conn2_res = client.post(
                "/api/v1/integrations/tally/connections",
                headers=roles["owner"],
                json={
                    "name": "Fresh Company Agent",
                    "tally_company_name": fresh_state.company_name,
                },
            )
            assert conn2_res.status_code == 201, conn2_res.text
            conn2_id = conn2_res.json()["connection"]["id"]
            tok2 = conn2_res.json()["agent_token"]

            t_host, t_port = empty_tally.url.removeprefix("http://").split(":")
            settings2 = AgentSettings(
                finpilot_api_base_url="http://testserver/api/v1",
                finpilot_connection_id=conn2_id,
                finpilot_agent_token=SecretStr(tok2),
                tally_host=f"http://{t_host}",
                tally_port=int(t_port),
                tally_timeout_seconds=1.0,
                tally_max_retries=1,
                tally_retry_backoff_seconds=0.01,
                execution_log_path=tmp_path / "fresh-agent.jsonl",
            )
            runner2 = TallyAgentRunner(
                settings=settings2,
                cloud_client=FinPilotCloudClient(
                    settings=settings2,
                    transport=_FastApiAppTransport(client),
                ),
                tally_client=LocalTallyClient(base_url=settings2.tally_base_url, max_retries=1),
            )
            runner2.run_once()

            new_brand_pdf = _render_text_to_pdf_bytes(
                _build_invoice_text(
                    header="TAX INVOICE / SALES INVOICE",
                    doc_no="SINV-AUTO-LEDGER-13",
                    doc_date=date.today().isoformat(),
                    due_date=date.today().isoformat(),
                    supplier_name="Empty Tally Co Pvt Ltd",
                    customer_name="Brand New Buyer Pvt Ltd",
                    gstin="24AAACN9999K1Z5",
                    pan="AAACN9999K",
                    billing_addr="Gujarat",
                    shipping_addr="Gujarat",
                    items=[("Custom Hardware", "84713010", "1", "2000.00", "2000.00")],
                    taxable="2000.00",
                    cgst="180.00",
                    sgst="180.00",
                    total="2360.00",
                )
            )
            up_res = client.post(
                "/api/v1/accounting/automation/upload",
                headers=acct_h,
                data={"tally_connection_id": conn2_id},
                files={"file": ("new_buyer.pdf", new_brand_pdf, "application/pdf")},
            )
            assert up_res.status_code == 201, up_res.text
            up_tx = up_res.json()
            assert up_tx["status"] == TradeTransactionStatus.NEEDS_MAPPING.value
            warn_codes = {w["code"] for w in up_tx["validation_warnings"]}
            assert "UNKNOWN_PARTY_LEDGER" in warn_codes
            assert "UNKNOWN_BASE_LEDGER" in warn_codes
            assert "UNKNOWN_TAX_LEDGER" in warn_codes

            create_res = client.post(
                f"/api/v1/accounting/automation/transactions/{up_tx['id']}/create-missing-ledgers",
                headers=acct_h,
                json={},
            )
            assert create_res.status_code == 202, create_res.text
            assert create_res.json()["posting_result"]["status"] == "creating_ledgers"

            # Execute queued create_ledger job via Tally Agent against MockTallyServer
            runner2.run_once()
            created_names = {entry["name"] for entry in fresh_state.created_ledgers}
            assert {
                "Brand New Buyer Pvt Ltd",
                "Sales Account",
                "Output CGST",
                "Output SGST",
            }.issubset(created_names)
            created_stock_names = {entry["name"] for entry in fresh_state.created_stock_items}
            assert "Custom Hardware" in created_stock_names

            rematched_tx = client.get(
                f"/api/v1/accounting/automation/transactions/{up_tx['id']}", headers=acct_h
            ).json()
            assert rematched_tx["status"] == TradeTransactionStatus.PENDING_REVIEWER.value
            assert rematched_tx["matched_party_ledger"] == "Brand New Buyer Pvt Ltd"
            assert rematched_tx["suggested_base_ledger"] == "Sales Account"
            assert rematched_tx["matched_stock_items"][0]["matched_stock_item"] == "Custom Hardware"
            assert rematched_tx["validation_warnings"] == []

            assert (
                client.post(
                    f"/api/v1/accounting/automation/transactions/{up_tx['id']}/reviewer-approve",
                    headers=rev_h,
                    json={},
                ).status_code
                == 200
            )
            assert (
                client.post(
                    f"/api/v1/accounting/automation/transactions/{up_tx['id']}/checker-approve",
                    headers={**chk_h, "Idempotency-Key": "chk-auto-ledger-13"},
                    json={},
                ).status_code
                == 200
            )
            # Simulate initial posting failure (e.g., TallyPrime EDU date rejection), then retry
            fresh_state.fail_next_n_requests = 3
            runner2.run_once()
            failed_auto_tx = client.get(
                f"/api/v1/accounting/automation/transactions/{up_tx['id']}", headers=acct_h
            ).json()
            assert failed_auto_tx["status"] == TradeTransactionStatus.FAILED.value
            assert failed_auto_tx["posting_result"]["status"] == "failed"
            assert failed_auto_tx["posting_result"]["error"]

            retry_res = client.post(
                f"/api/v1/accounting/automation/transactions/{up_tx['id']}/retry-post",
                headers=chk_h,
                json={"voucher_date": "2026-11-01"},
            )
            assert retry_res.status_code == 202, retry_res.text
            assert retry_res.json()["document_date"] == "2026-11-01"
            assert retry_res.json()["status"] == TradeTransactionStatus.APPROVED.value

            fresh_state.fail_next_n_requests = 0
            runner2.run_once()
            posted_auto_tx = client.get(
                f"/api/v1/accounting/automation/transactions/{up_tx['id']}", headers=acct_h
            ).json()
            assert posted_auto_tx["status"] == TradeTransactionStatus.POSTED.value
            assert posted_auto_tx["posting_result"]["status"] == "posted"
            assert posted_auto_tx["tally_voucher_id"]
            assert fresh_state.imported_vouchers[-1]["reference"] == "SINV-AUTO-LEDGER-13"


def test_gmail_imap_auto_fetch_processes_invoice_and_deduplicates(
    auto_env: tuple[TestClient, Path],
) -> None:
    from email.message import EmailMessage

    from app.modules.accounting.router import get_imap_factory

    client, tmp_path = auto_env
    state = MockTallyState()

    def _build_mime_email(
        *,
        sender: str,
        subject: str,
        filename: str,
        pdf_bytes: bytes,
    ) -> bytes:
        msg = EmailMessage()
        msg["From"] = f"Accounts <{sender}>"
        msg["To"] = "demoaccounts@gmail.com"
        msg["Subject"] = subject
        msg.set_content("Please find attached invoice.")
        msg.add_attachment(
            pdf_bytes,
            maintype="application",
            subtype="pdf",
            filename=filename,
        )
        return msg.as_bytes()

    inv_pdf = _render_text_to_pdf_bytes(
        _build_invoice_text(
            header="PURCHASE INVOICE",
            doc_no="PINV-GMAIL-101",
            doc_date=date.today().isoformat(),
            due_date=date.today().isoformat(),
            supplier_name="Beta Vendor LLP",
            customer_name="Trade Auto Org",
            gstin="29AAACB5678B1Z2",
            pan="AAACB5678B",
            billing_addr="Bengaluru",
            shipping_addr="Bengaluru",
            items=[("Industrial Widget A", "8481", "2", "500.00", "1000.00")],
            taxable="1000.00",
            cgst="90.00",
            sgst="90.00",
            total="1180.00",
        )
    )
    mailboxes: dict[int, bytes] = {
        10: _build_mime_email(
            sender="billing@betavendor.example",
            subject="Invoice PINV-GMAIL-101",
            filename="PINV-GMAIL-101.pdf",
            pdf_bytes=inv_pdf,
        ),
        11: _build_mime_email(
            sender="spammer@other.example",
            subject="Unrelated promo",
            filename="promo.pdf",
            pdf_bytes=inv_pdf,
        ),
        12: _build_mime_email(
            sender="vendor@betavendor.example",
            subject="Duplicate copy PINV-GMAIL-101",
            filename="PINV-GMAIL-101-dup.pdf",
            pdf_bytes=inv_pdf,
        ),
    }

    class MockIMAPClient:
        def __init__(self, host: str, port: int) -> None:
            assert host == "imap.gmail.com"
            assert port == 993
            self.logged_in: tuple[str, str] | None = None

        def login(self, user: str, password: str) -> tuple[str, list[bytes]]:
            self.logged_in = (user, password)
            return "OK", [b"Logged in"]

        def select(self, mailbox: str = "INBOX", readonly: bool = False) -> tuple[str, list[bytes]]:
            del readonly
            assert mailbox == "INBOX"
            return "OK", [b"3"]

        def uid(self, command: str, *args: str) -> tuple[str, list[object]]:
            assert self.logged_in == ("demoaccounts@gmail.com", "abcd1234efgh5678")
            if command == "SEARCH":
                return "OK", [" ".join(str(u) for u in sorted(mailboxes)).encode("ascii")]
            if command == "FETCH":
                uid_num = int(args[0])
                return "OK", [(b"1 (RFC822 {100})", mailboxes[uid_num])]
            return "OK", []

        def logout(self) -> tuple[str, list[bytes]]:
            return "BYE", [b"Logged out"]

    with MockTallyServer(state) as server:
        roles, _, _ = _bootstrap_org_team_and_tally(client, tmp_path, server.url)
        owner_h = roles["owner"]
        acct_h = roles["accountant"]

        # Configure Gmail App Password mailbox (spaces stripped, secret never returned in response)
        save_res = client.put(
            "/api/v1/accounting/automation/email-mailbox",
            headers=owner_h,
            json={
                "is_enabled": True,
                "auto_poll_enabled": True,
                "imap_host": "imap.gmail.com",
                "imap_port": 993,
                "email_address": "demoaccounts@gmail.com",
                "app_password": "abcd 1234 efgh 5678",
                "allowed_senders": ["@betavendor.example"],
            },
        )
        assert save_res.status_code == 200, save_res.text
        cfg_body = save_res.json()
        assert cfg_body["has_app_password"] is True
        assert "encrypted_app_password" not in cfg_body
        assert cfg_body["email_address"] == "demoaccounts@gmail.com"

        channels = client.get("/api/v1/accounting/automation/channels", headers=owner_h).json()
        assert any(c["channel_type"] == "email" and c["is_enabled"] is True for c in channels)

        app = client.app
        app.dependency_overrides[get_imap_factory] = lambda: (  # type: ignore[attr-defined]
            lambda host, port: MockIMAPClient(host, port)
        )
        try:
            sync_res = client.post(
                "/api/v1/accounting/automation/email-mailbox/sync",
                headers=acct_h,
            )
            assert sync_res.status_code == 200, sync_res.text
            s = sync_res.json()
            assert s["emails_checked"] == 3
            assert s["attachments_processed"] == 1
            assert s["duplicates_skipped"] == 1
            assert s["last_synced_uid"] == 12
            assert any("spammer@other.example" in msg for msg in s["skipped_reasons"])

            txs = client.get("/api/v1/accounting/automation/transactions", headers=acct_h).json()
            gmail_tx = next(t for t in txs if t["document_number"] == "PINV-GMAIL-101")
            assert gmail_tx["channel"] == IngestionChannelType.EMAIL.value
            assert gmail_tx["flow_side"] == "purchase"
            assert gmail_tx["matched_party_ledger"] == "Beta Vendor LLP"

            # Re-syncing advances UID cursor cleanly with 0 duplicate creations
            sync_again = client.post(
                "/api/v1/accounting/automation/email-mailbox/sync",
                headers=acct_h,
            )
            assert sync_again.status_code == 200
            assert sync_again.json()["emails_checked"] == 0
            assert sync_again.json()["attachments_processed"] == 0
        finally:
            app.dependency_overrides.pop(get_imap_factory, None)  # type: ignore[attr-defined]
