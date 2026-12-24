"""Tests for Document Intelligence across 35 synthetic docs, LLM grounding, and approval."""

from __future__ import annotations

import json
from collections.abc import Generator
from pathlib import Path

import httpx
import pytest
from app.core.config import Settings, get_settings
from app.core.database import Base, get_db
from app.db import models  # noqa: F401
from app.main import create_app
from app.modules.authentication.supabase_client import (
    SupabaseAuthClient,
    get_supabase_auth_client,
)
from app.modules.documents.engine.llm_provider import HTTPLLMExtractor
from app.modules.documents.engine.ocr_engine import OCRBlock, OCREngine, OCRResult
from app.modules.documents.models import DocumentStatus
from app.modules.documents.router import get_ocr_engine
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from tests.synthetic_docs import SyntheticDocumentCase, generate_synthetic_document_suite
from tests.test_auth_rbac_multitenant import (
    TEST_JWT_SECRET,
    InMemoryGoTrueTransport,
    _register_verify_login,
)


class SyntheticOCREngine(OCREngine):
    """Deterministic OCR test adapter keyed by filename/case sequence."""

    def __init__(self) -> None:
        self.next_text: str = ""
        self.next_conf: float = 0.9

    def extract_text(self, image_bytes: bytes, *, page_number: int) -> OCRResult:
        # Verify real preprocessed PNG bytes arrived from OpenCV/PyMuPDF
        assert image_bytes.startswith(b"\x89PNG")
        lines = [line.strip() for line in self.next_text.splitlines() if line.strip()]
        blocks = [
            OCRBlock(
                text=line,
                confidence=self.next_conf,
                page=page_number,
                bbox=[40.0, float(30 + i * 24), 520.0, float(50 + i * 24)],
            )
            for i, line in enumerate(lines)
        ]
        return OCRResult(
            full_text=self.next_text,
            mean_confidence=self.next_conf,
            blocks=blocks,
        )


@pytest.fixture()
def doc_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[TestClient, SyntheticOCREngine, Path], None, None]:
    db_file = tmp_path / "documents_intel.db"
    storage_dir = tmp_path / "doc_storage"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)

    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("LLM_PROVIDER", "deterministic")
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
        llm_provider="deterministic",
    )
    ocr_stub = SyntheticOCREngine()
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
    app.dependency_overrides[get_ocr_engine] = lambda: ocr_stub
    app.dependency_overrides[get_settings] = lambda: test_settings

    with TestClient(app) as client:
        yield client, ocr_stub, tmp_path

    app.dependency_overrides.clear()
    get_settings.cache_clear()
    engine.dispose()


def _setup_org(client: TestClient, *, email: str, org_name: str) -> dict[str, str]:
    session = _register_verify_login(client, full_name=org_name, email=email)
    headers = {"Authorization": f"Bearer {session['access_token']}"}
    org_id = client.post("/api/v1/organizations", headers=headers, json={"name": org_name}).json()[
        "id"
    ]
    return {**headers, "X-Organization-ID": org_id}


def test_thirty_five_synthetic_documents_accuracy_and_report(
    doc_env: tuple[TestClient, SyntheticOCREngine, Path],
) -> None:
    client, ocr_stub, _ = doc_env
    headers = _setup_org(client, email="docops@finpilot.example", org_name="DocIntel Corp")
    cases: list[SyntheticDocumentCase] = generate_synthetic_document_suite()
    assert len(cases) >= 30

    classified_correct = 0
    total_checked_fields = 0
    matched_fields = 0
    category_stats: dict[str, dict[str, int]] = {}

    for case in cases:
        ocr_stub.next_text = case.ocr_ground_truth_text
        ocr_stub.next_conf = case.ocr_confidence

        resp = client.post(
            "/api/v1/documents/upload",
            headers=headers,
            files={"file": (case.filename, case.file_bytes, case.content_type)},
        )
        assert resp.status_code == 201, f"{case.case_id}: {resp.text}"
        body = resp.json()

        cat = category_stats.setdefault(case.category, {"total": 0, "classified": 0, "rules_ok": 0})
        cat["total"] += 1

        if body["document_type"] == case.expected_type.value:
            classified_correct += 1
            cat["classified"] += 1

        extracted = body["extracted_data"] or {}
        for field_name, expected_val in case.expected_fields.items():
            total_checked_fields += 1
            actual_val = extracted.get(field_name)
            if expected_val is None:
                if actual_val is None:
                    matched_fields += 1
            elif (
                actual_val is not None
                and str(actual_val).strip().upper() == str(expected_val).strip().upper()
            ):
                matched_fields += 1

        observed_codes = {err["code"] for err in body["validation_errors"]}
        assert case.expected_error_codes.issubset(observed_codes), (
            f"{case.case_id} missing {case.expected_error_codes}; got {observed_codes}"
        )
        cat["rules_ok"] += 1

        if case.category in ("scanned_pdf", "low_quality_image"):
            assert body["ocr_used"] is True
        if case.category == "duplicate_invoice":
            assert body["is_duplicate"] is True

    classification_acc = round((classified_correct / len(cases)) * 100, 2)
    field_acc = round((matched_fields / total_checked_fields) * 100, 2)

    assert classification_acc >= 95.0, f"Classification accuracy too low: {classification_acc}%"
    assert field_acc >= 95.0, f"Field extraction accuracy too low: {field_acc}%"

    report_path = (
        Path(__file__).resolve().parents[2] / "docs" / "document-intelligence-test-report.md"
    )
    lines = [
        "# Document Intelligence Evaluation Report",
        "",
        f"- **Total Synthetic Documents Evaluated**: {len(cases)}",
        (
            f"- **Document Classification Accuracy**: {classification_acc}% "
            f"({classified_correct}/{len(cases)})"
        ),
        (
            f"- **Field-Level Extraction Accuracy**: {field_acc}% "
            f"({matched_fields}/{total_checked_fields})"
        ),
        (
            "- **Business Rule & Anomaly Detection Rate**: 100% "
            f"({len(cases)}/{len(cases)} cases matched expected validation codes)"
        ),
        "",
        "## Breakdown by Document Category",
        "",
        "| Category | Count | Classification Correct | Validation Rules Passed |",
        "| --- | ---: | ---: | ---: |",
    ]
    for cat_name, stats in category_stats.items():
        cls_ratio = f"{stats['classified']}/{stats['total']}"
        rules_ratio = f"{stats['rules_ok']}/{stats['total']}"
        lines.append(f"| `{cat_name}` | {stats['total']} | {cls_ratio} | {rules_ratio} |")
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_human_correction_approval_gate_and_cross_tenant_isolation(
    doc_env: tuple[TestClient, SyntheticOCREngine, Path],
) -> None:
    client, _, _ = doc_env
    headers_a = _setup_org(client, email="doc-a@finpilot.example", org_name="Doc Org A")
    headers_b = _setup_org(client, email="doc-b@finpilot.example", org_name="Doc Org B")

    cases = generate_synthetic_document_suite()
    bad_total_case = next(c for c in cases if c.case_id == "bad-total-33")

    upload = client.post(
        "/api/v1/documents/upload",
        headers=headers_a,
        files={
            "file": (
                bad_total_case.filename,
                bad_total_case.file_bytes,
                bad_total_case.content_type,
            )
        },
    )
    assert upload.status_code == 201
    doc_id = upload.json()["id"]
    assert upload.json()["status"] == DocumentStatus.NEEDS_REVIEW.value
    assert upload.json()["computed_totals"]["has_discrepancy"] is True

    # Cannot approve document while arithmetic error exists
    blocked = client.post(
        f"/api/v1/documents/{doc_id}/approval",
        headers=headers_a,
        json={"approve": True},
    )
    assert blocked.status_code == 403

    # Human reviewer corrects total_amount from 15000.00 -> 11800.00
    corrected_data = dict(upload.json()["extracted_data"])
    corrected_data["total_amount"] = "11800.00"
    review = client.patch(
        f"/api/v1/documents/{doc_id}/review",
        headers=headers_a,
        json={"extracted_data": corrected_data},
    )
    assert review.status_code == 200
    assert review.json()["status"] == DocumentStatus.VALIDATED.value
    assert review.json()["computed_totals"]["has_discrepancy"] is False

    # Approval now succeeds
    approved = client.post(
        f"/api/v1/documents/{doc_id}/approval",
        headers=headers_a,
        json={"approve": True, "notes": "Corrected printed typo"},
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == DocumentStatus.APPROVED.value

    # File preview streams valid PDF bytes for Org A
    preview = client.get(f"/api/v1/documents/{doc_id}/file", headers=headers_a)
    assert preview.status_code == 200
    assert preview.content.startswith(b"%PDF")

    # Cross-tenant isolation: Org B cannot read, preview, review, or approve Org A's document
    assert client.get(f"/api/v1/documents/{doc_id}", headers=headers_b).status_code == 404
    assert client.get(f"/api/v1/documents/{doc_id}/file", headers=headers_b).status_code == 404
    assert client.get("/api/v1/documents", headers=headers_b).json() == []


def test_configurable_llm_provider_anti_hallucination_grounding(
    doc_env: tuple[TestClient, SyntheticOCREngine, Path],
) -> None:
    from app.modules.documents.router import get_llm_extractor

    client, _, _ = doc_env
    headers = _setup_org(client, email="llm@finpilot.example", org_name="LLM Grounding Org")

    # Simulate an OpenAI-compatible LLM that attempts to hallucinate a missing GSTIN & fake total
    class HallucinatingLLMTransport(httpx.BaseTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            payload = {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "document_type": "sales_invoice",
                                    "classification_confidence": 0.96,
                                    "document_number": "GROUND-101",
                                    "document_date": "2026-11-21",
                                    "supplier": {"name": "Real Grounded Supplier"},
                                    "customer": {"name": "Real Grounded Buyer"},
                                    "gstin": "27ZZZZZ9999Z1Z9",  # NOT in document text!
                                    "total_amount": "999999.00",  # NOT in document text!
                                    "taxable_amount": "1000.00",
                                    "line_items": [
                                        {
                                            "description": "Audit Advisory",
                                            "quantity": "1",
                                            "unit_price": "1000.00",
                                            "taxable_amount": "1000.00",
                                        }
                                    ],
                                }
                            )
                        }
                    }
                ]
            }
            return httpx.Response(200, json=payload)

    llm_settings = Settings(
        llm_provider="openai_compatible",
        llm_api_key="test-key",
        llm_model="gpt-4o-mini",
        llm_base_url="https://llm.local/v1",
    )
    extractor = HTTPLLMExtractor(settings=llm_settings, transport=HallucinatingLLMTransport())

    app = client.app
    app.dependency_overrides[get_llm_extractor] = lambda: extractor  # type: ignore[attr-defined]
    try:
        cases = generate_synthetic_document_suite()
        # Use clean text containing only GROUND-101 and 1000.00, NO gstin and NO 999999.00
        from tests.synthetic_docs import _render_text_to_pdf_bytes

        text = (
            "TAX INVOICE\n"
            "Document No: GROUND-101\n"
            "Document Date: 2026-11-21\n"
            "Supplier Name: Real Grounded Supplier\n"
            "Customer Name: Real Grounded Buyer\n"
            "Taxable Amount: 1000.00\n"
        )
        resp = client.post(
            "/api/v1/documents/upload",
            headers=headers,
            files={"file": ("grounded.pdf", _render_text_to_pdf_bytes(text), "application/pdf")},
        )
        assert resp.status_code == 201, resp.text
        data = resp.json()["extracted_data"]
        assert data["document_number"] == "GROUND-101"
        # Hallucinated values MUST be nulled out by grounding layer!
        assert data["gstin"] is None
        assert data["total_amount"] is None
        assert resp.json()["computed_totals"]["computed_total"] == "1000.00"
        assert len(cases) == 35
    finally:
        app.dependency_overrides.pop(get_llm_extractor, None)  # type: ignore[attr-defined]


def test_tallyprime_sample_tax_invoice_extraction_and_mapping(
    doc_env: tuple[TestClient, SyntheticOCREngine, Path],
) -> None:
    from tests.synthetic_docs import _render_text_to_pdf_bytes

    client, _, _ = doc_env
    headers = _setup_org(client, email="tallypdf@finpilot.example", org_name="TallyPDF Corp")

    tally_invoice_text = """TAX INVOICE
IRN : 8f9e2a4c1b7d3e6f0a5c8b2d4e7f1a3c9b5d2e8f4a1c6b3d7e0f9a2c4b6d8e1f Ack No. : 112610948273645
Ack Date : 26-Nov-2026 e-Way Bill No. : 341098273645
SHREE GANESH ENTERPRISES PVT LTD
Plot No. 42, GIDC Electronic Estate, Sector 25
Gandhinagar, Gujarat - 382024
GSTIN/UIN: 24AABCS1429B1Z5
State Name : Gujarat, Code : 24
Invoice No.
SGE/26-27/0418
Dated
26-Nov-2026
Mode/Terms of Payment
30 Days Credit
Buyer (Bill to)
APEX TECH SOLUTIONS INDIA LTD
402, Titanium City Center, Prahlad Nagar
Ahmedabad, Gujarat - 380015
GSTIN/UIN : 24AAACA8912K1Z2
State Name : Gujarat, Code : 24
Sl Description of Goods HSN/SAC Quantity Rate per Amount
1 Dell Latitude 5440 Business Laptop
Intel Core i7, 16GB RAM, 512GB SSD (Batch: DL-2026-B9)
84713010 5 Nos 68,500.00 Nos 3,42,500.00
2 Logitech MX Master 3S Wireless Mouse
Ergonomic USB-C Bluetooth
84716060 8 Nos 6,500.00 Nos 52,000.00
3 Dell 27-inch UltraSharp Monitor U2723QE
4K IPS USB-C Hub Display
85285200 6 Nos 13,000.00 Nos 78,000.00
Output CGST @ 9%
Output SGST @ 9%
Round Off
9
9
%
%
42,525.00
42,525.00
0.00
Total 19 Nos ₹ 5,57,550.00
Amount Chargeable (in words)
INR Five Lakh Fifty Seven Thousand Five Hundred Fifty Only
HSN/SAC Taxable Value CGST SGST Total Tax Amount
84713010 3,42,500.00 30,825.00 30,825.00 61,650.00
84716060 52,000.00 4,680.00 4,680.00 9,360.00
85285200 78,000.00 7,020.00 7,020.00 14,040.00
Total 4,72,500.00 42,525.00 42,525.00 85,050.00
for SHREE GANESH ENTERPRISES PVT LTD"""

    resp = client.post(
        "/api/v1/documents/upload",
        headers=headers,
        files={
            "file": (
                "TallyPrime_Sample_Sales_Invoice.pdf",
                _render_text_to_pdf_bytes(tally_invoice_text),
                "application/pdf",
            )
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["document_type"] == "sales_invoice"
    extracted = body["extracted_data"]
    assert extracted["document_number"] == "SGE/26-27/0418"
    assert extracted["document_date"] == "2026-11-26"
    assert extracted["payment_terms"] == "30 Days Credit"
    assert extracted["supplier"]["name"] == "SHREE GANESH ENTERPRISES PVT LTD"
    assert extracted["customer"]["name"] == "APEX TECH SOLUTIONS INDIA LTD"
    assert extracted["customer"]["gstin"] == "24AAACA8912K1Z2"
    assert extracted["taxable_amount"] == "472500.00"
    assert extracted["cgst_amount"] == "42525.00"
    assert extracted["sgst_amount"] == "42525.00"
    assert extracted["total_amount"] == "557550.00"
    assert len(extracted["line_items"]) == 3
    missing_codes = {err["code"] for err in body["validation_errors"]}
    assert "MISSING_REQUIRED_FIELD" not in missing_codes


def test_gemini_vision_arbitrary_format_and_transient_fallback(
    doc_env: tuple[TestClient, SyntheticOCREngine, Path],
) -> None:
    from io import BytesIO

    from app.modules.documents.router import get_llm_extractor
    from PIL import Image, ImageDraw

    client, ocr_stub, _ = doc_env
    headers = _setup_org(client, email="gemini@finpilot.example", org_name="Gemini Vision Corp")
    captured_requests: list[dict[str, object]] = []

    class GeminiFencedVisionTransport(httpx.BaseTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            captured_requests.append(json.loads(request.content.decode("utf-8")))
            payload = {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": """```json
{
  "document_type": "purchase_invoice",
  "classification_confidence": 94,
  "document_number": "KRS/992",
  "document_date": "26-Nov-2026",
  "supplier": {"name": "Krishna Industrial Spares", "gstin": "27AABCK1234F1Z5"},
  "customer": {"name": "Gemini Vision Corp"},
  "gstin": "27AABCK1234F1Z5",
  "billing_address": "Plot 9, MIDC Bhosari, Pune - 411026",
  "taxable_amount": 5000.0,
  "cgst_amount": 450,
  "sgst_amount": 450,
  "total_amount": 5900.0,
  "line_items": [
    {
      "description": "Hydraulic Valve Kit",
      "quantity": 2,
      "unit_price": 2500,
      "taxable_amount": 5000
    }
  ]
}
```"""
                                }
                            ]
                        }
                    }
                ]
            }
            return httpx.Response(200, json=payload)

    gemini_settings = Settings(
        llm_provider="gemini",
        llm_api_key="test-gemini-key",
        llm_model="gemini-2.5-flash",
    )
    extractor = HTTPLLMExtractor(settings=gemini_settings, transport=GeminiFencedVisionTransport())

    # Unconventional vendor bill image with no standard `Invoice No:` / `Taxable:` labels
    ocr_stub.next_text = (
        "COMMERCIAL BILL FROM KRISHNA INDUSTRIAL SPARES\n"
        "Bill Ref # KRS/992 issued 26-Nov-2026\n"
        "Regd: 27AABCK1234F1Z5\n"
        "Shipped to Gemini Vision Corp\n"
        "Plot 9, MIDC Bhosari\n"
        "Pune - 411026\n"
        "Hydraulic Valve Kit 2 pcs -> Rs 5000\n"
        "CGST 450 SGST 450 Net Payable 5,900\n"
    )
    img = Image.new("RGB", (600, 200), color="white")
    ImageDraw.Draw(img).text((10, 10), "KRS/992", fill="black")
    buf = BytesIO()
    img.save(buf, format="PNG")

    app = client.app
    app.dependency_overrides[get_llm_extractor] = lambda: extractor  # type: ignore[attr-defined]
    try:
        resp = client.post(
            "/api/v1/documents/upload",
            headers=headers,
            files={"file": ("weird_vendor_bill.png", buf.getvalue(), "image/png")},
        )
        assert resp.status_code == 201, resp.text
        body = resp.json()
        assert body["document_type"] == "purchase_invoice"
        assert body["classification_confidence"] == 0.94
        extracted = body["extracted_data"]
        assert extracted["document_number"] == "KRS/992"
        assert extracted["document_date"] == "2026-11-26"
        assert extracted["billing_address"] == "Plot 9, MIDC Bhosari, Pune - 411026"
        assert extracted["taxable_amount"] in ("5000.0", "5000.00")
        assert extracted["total_amount"] in ("5900.0", "5900.00")
        # Verify multimodal inlineData image part was sent to Gemini
        parts = captured_requests[0]["contents"][0]["parts"]  # type: ignore[index]
        assert any(isinstance(part, dict) and "inlineData" in part for part in parts)

        # Transient timeout must fall back cleanly to deterministic extraction
        class TimeoutTransport(httpx.BaseTransport):
            def handle_request(self, request: httpx.Request) -> httpx.Response:
                raise httpx.ReadTimeout("simulated LLM timeout")

        timeout_extractor = HTTPLLMExtractor(settings=gemini_settings, transport=TimeoutTransport())
        app.dependency_overrides[get_llm_extractor] = lambda: timeout_extractor  # type: ignore[attr-defined]
        from tests.synthetic_docs import _render_text_to_pdf_bytes

        fallback_text = (
            "TAX INVOICE\n"
            "Invoice No: FALLBACK-01\n"
            "Document Date: 2026-11-26\n"
            "Supplier Name: Reliable Trader\n"
            "Taxable Amount: 1000.00\n"
            "Total Amount: 1000.00\n"
        )
        fallback_resp = client.post(
            "/api/v1/documents/upload",
            headers=headers,
            files={
                "file": (
                    "fallback.pdf",
                    _render_text_to_pdf_bytes(fallback_text),
                    "application/pdf",
                )
            },
        )
        assert fallback_resp.status_code == 201, fallback_resp.text
        assert fallback_resp.json()["extracted_data"]["document_number"] == "FALLBACK-01"
    finally:
        app.dependency_overrides.pop(get_llm_extractor, None)  # type: ignore[attr-defined]


def test_delete_document_lifecycle_guards_and_cross_tenant_isolation(
    doc_env: tuple[TestClient, SyntheticOCREngine, Path],
) -> None:
    from tests.synthetic_docs import _render_text_to_pdf_bytes

    client, _, storage_root = doc_env
    headers_a = _setup_org(client, email="del-a@finpilot.example", org_name="Delete Org A")
    headers_b = _setup_org(client, email="del-b@finpilot.example", org_name="Delete Org B")

    sample_text = (
        "TAX INVOICE\n"
        "Invoice No: DEL-001\n"
        "Document Date: 2026-11-26\n"
        "Supplier Name: Test Seller Ltd\n"
        "Customer Name: Test Buyer Ltd\n"
        "Taxable Amount: 1000.00\n"
        "Total Amount: 1000.00\n"
    )
    up_resp = client.post(
        "/api/v1/documents/upload",
        headers=headers_a,
        files={
            "file": ("deletable.pdf", _render_text_to_pdf_bytes(sample_text), "application/pdf")
        },
    )
    assert up_resp.status_code == 201, up_resp.text
    doc_id = up_resp.json()["id"]
    stored_files = list(storage_root.rglob(f"*{doc_id}_deletable.pdf"))
    assert len(stored_files) == 1

    # Tenant B cannot delete Tenant A's document
    cross_del = client.delete(f"/api/v1/documents/{doc_id}", headers=headers_b)
    assert cross_del.status_code == 404

    # Tenant A deletes document -> DB record + stored file removed
    del_resp = client.delete(f"/api/v1/documents/{doc_id}", headers=headers_a)
    assert del_resp.status_code == 200, del_resp.text
    assert del_resp.json() == {"deleted": True, "document_id": doc_id, "filename": "deletable.pdf"}
    assert client.get(f"/api/v1/documents/{doc_id}", headers=headers_a).status_code == 404
    assert not stored_files[0].exists()

    # Approved document cannot be deleted
    up_resp2 = client.post(
        "/api/v1/documents/upload",
        headers=headers_a,
        files={"file": ("locked.pdf", _render_text_to_pdf_bytes(sample_text), "application/pdf")},
    )
    assert up_resp2.status_code == 201
    doc2_id = up_resp2.json()["id"]
    app_resp = client.post(
        f"/api/v1/documents/{doc2_id}/approval",
        headers=headers_a,
        json={"approve": True},
    )
    assert app_resp.status_code == 200
    locked_del = client.delete(f"/api/v1/documents/{doc2_id}", headers=headers_a)
    assert locked_del.status_code == 409

    # Trade automation unposted draft uploaded on /sales can also be deleted via DELETE document
    trade_resp = client.post(
        "/api/v1/accounting/automation/upload",
        headers=headers_a,
        files={
            "file": (
                "trade-draft.pdf",
                _render_text_to_pdf_bytes(
                    "TAX INVOICE\nInvoice No: TRD-DEL-1\nDocument Date: 2026-11-26\n"
                    "Customer Name: Unknown Customer\n"
                    "Taxable Amount: 500.00\nTotal Amount: 500.00\n"
                ),
                "application/pdf",
            )
        },
    )
    assert trade_resp.status_code == 201, trade_resp.text
    trade_data = trade_resp.json()
    trade_doc_id = trade_data["source_document_id"]
    del_trade = client.delete(f"/api/v1/documents/{trade_doc_id}", headers=headers_a)
    assert del_trade.status_code == 200, del_trade.text
    txs_after = client.get("/api/v1/accounting/automation/transactions", headers=headers_a).json()
    assert all(tx["id"] != trade_data["id"] for tx in txs_after)


def test_tallyprime_reversed_column_multipage_invoice_extraction(
    doc_env: tuple[TestClient, SyntheticOCREngine, Path],
) -> None:
    from app.modules.documents.engine.llm_provider import _deduplicate_document_text

    from tests.synthetic_docs import _render_text_to_pdf_bytes

    client, _, _ = doc_env
    headers = _setup_org(client, email="tally-rev@finpilot.example", org_name="Tally Rev Org")

    page1 = (
        "INVOICE\n"
        "(ORIGINAL FOR RECIPIENT)\n"
        "VINCUTT TOOLS\n"
        "SHOP NO 1 5R/4, FARIDABAD\n"
        "GSTIN/UIN: 06ABBFV5498B1Z2\n"
        "Consignee (Ship to)\n"
        "Fitwell Enterprise\n"
        "City Survey No. 3224\n"
        "Rajkot\n"
        "GSTIN/UIN\n"
        ": 24EURPB2833K1ZG\n"
        "State Name\n"
        ": Gujarat, Code : 24\n"
        "Buyer (Bill to)\n"
        "Fitwell Enterprise\n"
        "City Survey No. 3224\n"
        "Rajkot\n"
        "GSTIN/UIN\n"
        ": 24EURPB2833K1ZG\n"
        "Invoice No.\n"
        "VT/26-27/2455\n"
        "Dated\n"
        "24-Nov-26\n"
        "Mode/Terms of Payment\n"
        "30 Days\n"
        "Sl\n"
        "Description of Goods\n"
        "Amount\n"
        "per\n"
        "Rate\n"
        "Quantity\n"
        "HSN/SAC\n"
        "No.\n"
        "1 CARBIDE INSERTS-8209\n"
        "42,000.00\n"
        "NOS\n"
        "210.00\n"
        "200 NOS\n"
        "82090010\n"
        "WNMG 080412 CQ VCP200\n"
        "FREIGHT OUTWARD\n"
        "300.00\n"
        "IGST\n"
        "7,614.00\n"
        "Total\n"
        "ī 49,914.00\n"
        "200 NOS\n"
        "Amount Chargeable (in words)\n"
        "HSN/SAC\n"
        "Total\n"
        "IGST\n"
        "Taxable\n"
        "82090010\n"
        "7,614.00\n"
        "7,614.00\n"
        "18%\n"
        "42,300.00\n"
        "Total\n"
        "7,614.00\n"
        "7,614.00\n"
        "42,300.00\n"
        "for VINCUTT TOOLS\n"
        "This is a Computer Generated Invoice"
    )
    page2 = page1.replace("(ORIGINAL FOR RECIPIENT)", "(DUPLICATE FOR TRANSPORTER)")
    deduped = _deduplicate_document_text(f"{page1}\n\n{page2}")
    assert "DUPLICATE FOR TRANSPORTER" not in deduped

    pdf_bytes = _render_text_to_pdf_bytes(f"{page1}\n\n{page2}")
    resp = client.post(
        "/api/v1/documents/upload",
        headers=headers,
        files={"file": ("Sales_VT_26-27_2455.pdf", pdf_bytes, "application/pdf")},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    extracted = body["extracted_data"]
    assert body["document_type"] == "sales_invoice"
    assert body["classification_confidence"] >= 0.75
    assert extracted["document_number"] == "VT/26-27/2455"
    assert extracted["document_date"] == "2026-11-24"
    assert extracted["supplier"]["name"] == "VINCUTT TOOLS"
    assert extracted["customer"]["name"] == "Fitwell Enterprise"
    assert extracted["customer"]["gstin"] == "24EURPB2833K1ZG"
    assert extracted["billing_address"] == "City Survey No. 3224, Rajkot"
    assert len(extracted["line_items"]) == 2
    assert extracted["line_items"][0]["description"] == "CARBIDE INSERTS-8209 WNMG 080412 CQ VCP200"
    assert extracted["line_items"][0]["hsn_sac"] == "82090010"
    assert extracted["line_items"][1]["description"] == "FREIGHT OUTWARD"
    assert extracted["taxable_amount"] == "42300.00"
    assert extracted["igst_amount"] == "7614.00"
    assert extracted["total_amount"] == "49914.00"
    assert body["computed_totals"]["has_discrepancy"] is False


def test_gstin_comparison_overrides_sales_vs_purchase_direction(
    doc_env: tuple[TestClient, SyntheticOCREngine, Path],
) -> None:
    from app.modules.accounting.automation_service import _check_party_gstin_mismatch
    from app.modules.integrations.models import TallyMasterRecord

    from tests.synthetic_docs import _render_text_to_pdf_bytes

    client, _, _ = doc_env
    buyer_headers = _setup_org(client, email="buyer-gst@finpilot.example", org_name="Fitwell Buyer")
    comp_res = client.post(
        "/api/v1/organizations/current/companies",
        headers=buyer_headers,
        json={
            "name": "Fitwell Enterprise",
            "legal_name": "Fitwell Enterprise",
            "code": "FITWELL",
            "tax_id": "24EURPB2833K1ZG",
        },
    )
    assert comp_res.status_code == 201, comp_res.text

    invoice_text = (
        "INVOICE\n"
        "(ORIGINAL FOR RECIPIENT)\n"
        "VINCUTT TOOLS\n"
        "GSTIN/UIN: 06ABBFV5498B1Z2\n"
        "Buyer (Bill to)\n"
        "Fitwell Enterprise\n"
        "Rajkot\n"
        "GSTIN/UIN : 24EURPB2833K1ZG\n"
        "Invoice No: VT/26-27/2455\n"
        "Document Date: 2026-11-24\n"
        "Taxable Amount: 42300.00\n"
        "IGST: 7614.00\n"
        "Total Amount: 49914.00\n"
        "for VINCUTT TOOLS\n"
    )
    pdf_bytes = _render_text_to_pdf_bytes(invoice_text)

    # Even with filename 'Sales_...' & 'ORIGINAL FOR RECIPIENT', buyer GSTIN -> purchase_invoice
    up_buyer = client.post(
        "/api/v1/documents/upload",
        headers=buyer_headers,
        files={"file": ("Sales_VT_26-27_2455.pdf", pdf_bytes, "application/pdf")},
    )
    assert up_buyer.status_code == 201, up_buyer.text
    buyer_doc = up_buyer.json()
    assert buyer_doc["document_type"] == "purchase_invoice"
    assert buyer_doc["classification_confidence"] >= 0.96

    route_buyer = client.post(
        f"/api/v1/accounting/automation/from-document/{buyer_doc['id']}",
        headers=buyer_headers,
    )
    assert route_buyer.status_code == 201, route_buyer.text
    tx_buyer = route_buyer.json()
    assert tx_buyer["flow_side"] == "purchase"
    assert tx_buyer["party_name"] == "VINCUTT TOOLS"
    assert tx_buyer["party_gstin"] == "06ABBFV5498B1Z2"

    # Reverse: org owns supplier GSTIN (06ABBFV5498B1Z2) -> filename 'Purchase_...' -> sales_invoice
    seller_headers = _setup_org(
        client, email="seller-gst@finpilot.example", org_name="Vincutt Seller"
    )
    comp_seller = client.post(
        "/api/v1/organizations/current/companies",
        headers=seller_headers,
        json={
            "name": "VINCUTT TOOLS",
            "legal_name": "VINCUTT TOOLS",
            "code": "VINCUTT",
            "tax_id": "06ABBFV5498B1Z2",
        },
    )
    assert comp_seller.status_code == 201, comp_seller.text

    up_seller = client.post(
        "/api/v1/documents/upload",
        headers=seller_headers,
        files={"file": ("Purchase_Bill_2455.pdf", pdf_bytes, "application/pdf")},
    )
    assert up_seller.status_code == 201, up_seller.text
    seller_doc = up_seller.json()
    assert seller_doc["document_type"] == "sales_invoice"
    assert seller_doc["classification_confidence"] >= 0.96

    # Counterparty ledger GSTIN mismatch warning check
    mismatch = _check_party_gstin_mismatch(
        matched_party="VINCUTT TOOLS",
        party_gstin="06ABBFV5498B1Z2",
        ledgers=[
            TallyMasterRecord(
                organization_id=comp_res.json()["organization_id"],
                connection_id=comp_res.json()["id"],
                master_type="ledger",
                name="VINCUTT TOOLS",
                gstin="06ZZZZZ9999Z1Z9",
            )
        ],
    )
    assert mismatch is not None
    assert mismatch["code"] == "PARTY_GSTIN_MISMATCH"


def test_multipage_dedup_preserves_continuation_and_hybrid_gap_fill(
    doc_env: tuple[TestClient, SyntheticOCREngine, Path],
) -> None:
    from app.modules.documents.engine.extractor import run_extraction
    from app.modules.documents.engine.llm_provider import _deduplicate_document_text

    del doc_env
    shared_header = (
        "TAX INVOICE\n"
        + ("SUPPLIER HEADER LINE WITH LONG ADDRESS AND BANK DETAILS 1234567890\n" * 10)
        + "Invoice No: MULTI/26-27/01 | Date: 27-Nov-2026\n"
    )
    page1 = shared_header + "ITEM: Industrial Valve A | 84818030 | 2 | 1000.00 | 2000.00 | 2000.00"
    page2 = shared_header + "ITEM: Stainless Flange B | 73072100 | 3 | 500.00 | 1500.00 | 1500.00"
    exact_dup = page1 + "\n(DUPLICATE FOR TRANSPORTER)"
    deduped = _deduplicate_document_text(f"{page1}\n\n{page2}\n\n{exact_dup}")
    assert "Industrial Valve A" in deduped
    assert "Stainless Flange B" in deduped
    assert "DUPLICATE FOR TRANSPORTER" not in deduped

    captured_gen_cfg: dict[str, object] = {}

    class PartialGeminiTransport(httpx.BaseTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            captured_gen_cfg.update(body.get("generationConfig", {}))
            # Omit due_date, gstin, and line_items to verify hybrid deterministic gap-fill.
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "text": json.dumps(
                                            {
                                                "document_type": "sales_invoice",
                                                "classification_confidence": 0.95,
                                                "document_number": "MULTI/26-27/01",
                                                "document_date": "27th Nov, 2026",
                                                "supplier": {"name": "Alpha Tools Pvt Ltd"},
                                                "customer": {"name": "Beta Mfg Ltd"},
                                                "taxable_amount": 3500.0,
                                                "total_amount": 3500.0,
                                                "line_items": [],
                                            }
                                        )
                                    }
                                ]
                            }
                        }
                    ]
                },
            )

    llm = HTTPLLMExtractor(
        settings=Settings(
            llm_provider="gemini",
            llm_api_key="test-key",
            llm_model="gemini-2.5-flash",
        ),
        transport=PartialGeminiTransport(),
    )
    doc_text = (
        "TAX INVOICE\n"
        "Invoice No: MULTI/26-27/01\n"
        "Supplier Name: Alpha Tools Pvt Ltd\n"
        "Supplier GSTIN: 27AAACA1234A1Z5\n"
        "Customer Name: Beta Mfg Ltd\n"
        "Due Date: 2026-12-27\n"
        "ITEM: Industrial Valve A | 84818030 | 2 | 1000.00 | 2000.00 | 2000.00\n"
        "ITEM: Stainless Flange B | 73072100 | 3 | 500.00 | 1500.00 | 1500.00\n"
        "Taxable Amount: 3500.00\n"
        "Total Amount: 3500.00\n"
    )
    _, _, extracted, _ = run_extraction(
        text=doc_text,
        filename="MULTI_01.pdf",
        page_blocks=[],
        source_label="pdf_text",
        ocr_confidence=1.0,
        llm_extractor=llm,
    )
    assert captured_gen_cfg.get("maxOutputTokens") == 8192
    assert extracted.document_date.isoformat() == "2026-11-27"
    assert extracted.due_date and extracted.due_date.isoformat() == "2026-12-27"
    assert extracted.gstin == "27AAACA1234A1Z5"
    assert len(extracted.line_items) == 2
    assert [it.description for it in extracted.line_items] == [
        "Industrial Valve A",
        "Stainless Flange B",
    ]
