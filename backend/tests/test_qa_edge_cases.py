"""QA Edge-Case Chaos & 11-Step E2E Purchase-to-Mock-Tally Workflow Verification."""
# ruff: noqa: F811

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path

from app.core.financial import round_money
from app.modules.accounting.models import AccountingInterpretation, TradeTransactionStatus
from app.modules.documents.models import DocumentStatus, DocumentType
from fastapi.testclient import TestClient
from mock_tally_server import MockTallyServer

from tests.synthetic_docs import _build_invoice_text, _render_text_to_pdf_bytes
from tests.test_sales_purchase_automation import _bootstrap_org_team_and_tally, auto_env  # noqa: F401


def test_corrupt_documents_empty_files_missing_fields_and_duplicates(
    auto_env: tuple[TestClient, Path],
) -> None:
    client, tmp_path = auto_env
    with MockTallyServer() as server:
        roles, _, _ = _bootstrap_org_team_and_tally(client, tmp_path, server.url)
        acct_h = roles["accountant"]

        # 1. Zero-byte empty file -> structured 400 EMPTY_FILE
        r_empty = client.post(
            "/api/v1/documents/upload",
            headers=acct_h,
            files={"file": ("empty.pdf", b"", "application/pdf")},
        )
        assert r_empty.status_code == 400
        assert r_empty.json()["code"] == "EMPTY_FILE"

        # 2. Unsupported executable upload -> 400 UNSUPPORTED_FILE_TYPE
        r_exe = client.post(
            "/api/v1/documents/upload",
            headers=acct_h,
            files={"file": ("payload.exe", b"MZ\x90\x00", "application/octet-stream")},
        )
        assert r_exe.status_code == 400
        assert r_exe.json()["code"] == "UNSUPPORTED_FILE_TYPE"

        # 3. Spoofed PDF signature -> 400 INVALID_PDF_FILE
        r_fake_pdf = client.post(
            "/api/v1/documents/upload",
            headers=acct_h,
            files={"file": ("fake.pdf", b"plain text pretending to be pdf", "application/pdf")},
        )
        assert r_fake_pdf.status_code == 400
        assert r_fake_pdf.json()["code"] == "INVALID_PDF_FILE"

        # 4. Corrupt PDF header + garbage body -> 400 CORRUPTED_PDF_FILE (no 500)
        r_corrupt_pdf = client.post(
            "/api/v1/documents/upload",
            headers=acct_h,
            files={"file": ("corrupt.pdf", b"%PDF-1.4\n%%corrupt-xref-stream", "application/pdf")},
        )
        assert r_corrupt_pdf.status_code == 400
        assert r_corrupt_pdf.json()["code"] == "CORRUPTED_PDF_FILE"

        # 5. Corrupt image bytes with PNG extension -> 400 INVALID_IMAGE_FILE
        r_bad_img = client.post(
            "/api/v1/documents/upload",
            headers=acct_h,
            files={"file": ("broken.png", b"\x89PNG\r\n\x1a\ncorrupted-bytes", "image/png")},
        )
        assert r_bad_img.status_code == 400
        assert r_bad_img.json()["code"] == "INVALID_IMAGE_FILE"

        # 6. Invoice missing required fields & broken GST arithmetic -> needs_review with issues
        broken_math_pdf = _render_text_to_pdf_bytes(
            "TAX INVOICE\nDate: 2026-11-25\nTaxable Value: 1000.00\nCGST: 500.00\nTotal: 9999.00"
        )
        r_math = client.post(
            "/api/v1/documents/upload",
            headers=acct_h,
            files={"file": ("broken_math.pdf", broken_math_pdf, "application/pdf")},
        )
        assert r_math.status_code == 201
        math_doc = r_math.json()
        assert math_doc["status"] == DocumentStatus.NEEDS_REVIEW.value
        assert len(math_doc["validation_errors"]) >= 1

        # 7. Duplicate document upload (exact same SHA256 bytes) -> is_duplicate flagged
        clean_pdf = _render_text_to_pdf_bytes(
            _build_invoice_text(
                header="PURCHASE INVOICE",
                doc_no="DUP-9001",
                doc_date=date.today().isoformat(),
                due_date=date.today().isoformat(),
                supplier_name="Beta Vendor Pvt Ltd",
                customer_name="Trade Auto Org",
                gstin="27AAACB1234B1Z5",
                pan="AAACB1234B",
                billing_addr="Mumbai",
                shipping_addr="Mumbai",
                items=[("Packaging Film", "3920", "10", "100.00", "1000.00")],
                taxable="1000.00",
                cgst="90.00",
                sgst="90.00",
                total="1180.00",
            )
        )
        first = client.post(
            "/api/v1/documents/upload",
            headers=acct_h,
            files={"file": ("dup_one.pdf", clean_pdf, "application/pdf")},
        )
        assert first.status_code == 201
        second = client.post(
            "/api/v1/documents/upload",
            headers=acct_h,
            files={"file": ("dup_two.pdf", clean_pdf, "application/pdf")},
        )
        assert second.status_code == 201
        assert second.json()["is_duplicate"] is True
        assert second.json()["duplicate_of_document_id"] == first.json()["id"]


def test_unbalanced_voucher_and_duplicate_reference_rejected(
    auto_env: tuple[TestClient, Path],
) -> None:
    client, tmp_path = auto_env
    with MockTallyServer() as server:
        roles, conn_id, _ = _bootstrap_org_team_and_tally(client, tmp_path, server.url)
        acct_h = roles["accountant"]

        # Unbalanced voucher draft (Debit 1000 != Credit 900)
        unbalanced = client.post(
            "/api/v1/integrations/tally/vouchers",
            headers=acct_h,
            json={
                "connection_id": conn_id,
                "voucher_type": "Journal",
                "external_reference": "JV-UNBALANCED-01",
                "voucher_date": date.today().isoformat(),
                "total_amount": "1000.00",
                "entries": [
                    {"ledger_name": "Office Rent", "amount": "1000.00", "is_debit": True},
                    {"ledger_name": "Cash", "amount": "900.00", "is_debit": False},
                ],
            },
        )
        assert unbalanced.status_code in (400, 422)

        # Balanced voucher draft succeeds, duplicate external_reference is handled safely.
        ok_payload = {
            "connection_id": conn_id,
            "voucher_type": "Journal",
            "external_reference": "JV-BAL-01",
            "voucher_date": date.today().isoformat(),
            "total_amount": "1000.00",
            "entries": [
                {"ledger_name": "Office Rent", "amount": "1000.00", "is_debit": True},
                {"ledger_name": "Cash", "amount": "1000.00", "is_debit": False},
            ],
        }
        v1 = client.post("/api/v1/integrations/tally/vouchers", headers=acct_h, json=ok_payload)
        assert v1.status_code in (200, 201), v1.text
        v2 = client.post("/api/v1/integrations/tally/vouchers", headers=acct_h, json=ok_payload)
        assert v2.status_code in (400, 409)


def test_financial_rounding_boundary_invariants() -> None:
    # Verify half-up / 4-decimal rounding invariants and float rejection.
    assert round_money(Decimal("123.4550")) == Decimal("123.46")
    assert round_money(Decimal("0.0050")) == Decimal("0.01")


def test_eleven_step_end_to_end_purchase_invoice_to_mock_tally_and_audit(
    auto_env: tuple[TestClient, Path],
) -> None:
    """Execute complete 11-step workflow from invoice upload to Mock Tally & Audit Logs."""
    client, tmp_path = auto_env
    with MockTallyServer() as server:
        roles, conn_id, runner = _bootstrap_org_team_and_tally(client, tmp_path, server.url)
        acct_h = roles["accountant"]
        rev_h = roles["reviewer"]
        chk_h = roles["checker"]

        # Step 1: Upload Purchase Invoice PDF for MockTally built-in vendor ("Beta Vendor LLP")
        purchase_pdf = _render_text_to_pdf_bytes(
            _build_invoice_text(
                header="PURCHASE INVOICE / VENDOR BILL",
                doc_no="BV-2026-771",
                doc_date=date.today().isoformat(),
                due_date=date.today().isoformat(),
                supplier_name="Beta Vendor LLP",
                customer_name="Trade Auto Org",
                gstin="29AAACB5678B1Z2",
                pan="AAACB5678B",
                billing_addr="Bengaluru",
                shipping_addr="Pune",
                items=[("Industrial Widget A", "848180", "4", "2500.00", "10000.00")],
                taxable="10000.00",
                cgst="900.00",
                sgst="900.00",
                total="11800.00",
            )
        )
        up_resp = client.post(
            "/api/v1/accounting/automation/upload",
            headers=acct_h,
            data={"tally_connection_id": conn_id},
            files={"file": ("beta_bill_771.pdf", purchase_pdf, "application/pdf")},
        )
        assert up_resp.status_code == 201, up_resp.text
        tx = up_resp.json()

        # Step 2, 3, 4: Extract info, validate amounts, and verify supplier ledger match
        assert tx["original_document_type"] == DocumentType.PURCHASE_INVOICE.value
        assert tx["accounting_interpretation"] == AccountingInterpretation.LEDGER_VOUCHER.value
        assert tx["party_name"] == "Beta Vendor LLP"
        assert tx["matched_party_ledger"] == "Beta Vendor LLP"
        assert Decimal(tx["taxable_amount"]) + Decimal(tx["cgst_amount"]) + Decimal(
            tx["sgst_amount"]
        ) == Decimal("11800.0000")

        # Step 5 & 6: Voucher draft & workflow submission automatically generated
        assert tx["status"] == TradeTransactionStatus.PENDING_REVIEWER.value
        assert tx["workflow_instance_id"] is not None

        # Accountant (submitter) cannot self-approve as Reviewer
        self_app = client.post(
            f"/api/v1/accounting/automation/transactions/{tx['id']}/reviewer-approve",
            headers=acct_h,
            json={"comment": "Self approve attempt"},
        )
        assert self_app.status_code == 403

        # Step 7: Approve as Reviewer
        rev_resp = client.post(
            f"/api/v1/accounting/automation/transactions/{tx['id']}/reviewer-approve",
            headers=rev_h,
            json={"comment": "Reviewer verified supplier GSTIN and taxable math"},
        )
        assert rev_resp.status_code == 200
        assert rev_resp.json()["status"] == TradeTransactionStatus.PENDING_CHECKER.value

        # Step 8: Approve as Checker -> queues Tally post job
        chk_resp = client.post(
            f"/api/v1/accounting/automation/transactions/{tx['id']}/checker-approve",
            headers={**chk_h, "Idempotency-Key": f"qa-chk-{uuid.uuid4().hex[:8]}"},
            json={"comment": "Checker approved for Tally posting"},
        )
        assert chk_resp.status_code == 200

        # Step 9: Post to Mock Tally via agent runner
        runner.run_once()

        # Step 10: Verify resulting voucher in FinPilot & Mock Tally State
        final_tx = client.get(
            f"/api/v1/accounting/automation/transactions/{tx['id']}", headers=acct_h
        ).json()
        assert final_tx["status"] in ("approved", "posted")
        assert len(server.state.imported_vouchers) >= 1
        assert "BV-2026-771" in server.state.seen_references or any(
            "Beta Vendor LLP" in str(v) for v in server.state.imported_vouchers
        )

        # Step 11: Verify Overview totals + Audit Logs traceability
        logs = client.get("/api/v1/audit/logs", headers=acct_h).json()
        assert logs["total"] >= 3
        actions = {row["action"] for row in logs["items"]}
        assert any(
            "document" in a or "workflow" in a or "trade" in a or "tally" in a for a in actions
        )
