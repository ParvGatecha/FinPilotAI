"""Synthetic 35-document generator (clean PDFs, scanned PDFs, degraded images, and edge cases)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import cv2
import fitz
import numpy as np
from app.modules.documents.models import DocumentType
from PIL import Image, ImageDraw


@dataclass(frozen=True)
class SyntheticDocumentCase:
    """Synthetic document bytes paired with ground-truth labels and expected validation codes."""

    case_id: str
    category: str
    filename: str
    content_type: str
    file_bytes: bytes
    ocr_ground_truth_text: str
    expected_type: DocumentType
    expected_fields: dict[str, Any]
    expected_error_codes: set[str]
    ocr_confidence: float = 0.94


def _render_text_to_pdf_bytes(text: str) -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((40, 50), text, fontsize=10, fontname="helv")
    pdf_bytes = doc.tobytes()
    doc.close()
    return pdf_bytes


def _render_text_to_png_bytes(
    text: str,
    *,
    blur_ksize: int = 0,
    noise_sigma: float = 0.0,
    skew_deg: float = 0.0,
    low_contrast: bool = False,
) -> bytes:
    img = Image.new("RGB", (900, 1100), color=(240, 240, 240) if low_contrast else (255, 255, 255))
    draw = ImageDraw.Draw(img)
    fg = (165, 165, 165) if low_contrast else (15, 15, 15)
    y = 40
    for line in text.splitlines():
        draw.text((40, y), line, fill=fg)
        y += 24

    if low_contrast:
        img = img.resize((420, 520))
    arr = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
    if skew_deg != 0.0:
        h, w = arr.shape[:2]
        m = cv2.getRotationMatrix2D((w // 2, h // 2), skew_deg, 1.0)
        arr = cv2.warpAffine(arr, m, (w, h), borderMode=cv2.BORDER_REPLICATE)
    if noise_sigma > 0:
        rng = np.random.default_rng(42)
        noise = rng.normal(0, noise_sigma, arr.shape)
        arr = np.clip(arr.astype(np.float32) + noise, 0, 255).astype(np.uint8)
    if blur_ksize >= 3:
        arr = cv2.GaussianBlur(arr, (blur_ksize, blur_ksize), 0)

    ok, encoded = cv2.imencode(".png", arr)
    assert ok
    return encoded.tobytes()


def _render_scanned_pdf_bytes(text: str) -> bytes:
    png = _render_text_to_png_bytes(text)
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_image(page.rect, stream=png)
    pdf_bytes = doc.tobytes()
    doc.close()
    return pdf_bytes


def _build_invoice_text(
    *,
    header: str,
    doc_no: str,
    doc_date: str,
    due_date: str | None,
    supplier_name: str,
    customer_name: str,
    gstin: str | None,
    pan: str | None,
    billing_addr: str,
    shipping_addr: str,
    items: list[tuple[str, str, str, str, str]],
    taxable: str | None,
    cgst: str | None = None,
    sgst: str | None = None,
    igst: str | None = None,
    total: str | None = None,
    terms: str = "Net 30 Days",
    extra_lines: list[str] | None = None,
) -> str:
    lines = [header]
    if doc_no:
        lines.append(f"Document No: {doc_no}")
    if doc_date:
        lines.append(f"Document Date: {doc_date}")
    if due_date:
        lines.append(f"Due Date: {due_date}")
    lines.append(f"Payment Terms: {terms}")
    lines.append(f"Supplier Name: {supplier_name}")
    if gstin:
        lines.append(f"Supplier GSTIN: {gstin}")
    if pan:
        lines.append(f"Supplier PAN: {pan}")
    lines.append(f"Customer Name: {customer_name}")
    lines.append(f"Billing Address: {billing_addr}")
    lines.append(f"Shipping Address: {shipping_addr}")
    if extra_lines:
        lines.extend(extra_lines)
    lines.append("Line Items:")
    for desc, hsn, qty, rate, amt in items:
        lines.append(f"{desc} | {hsn} | {qty} | {rate} | {amt} | {amt}")
    if taxable is not None:
        lines.append(f"Taxable Amount: {taxable}")
    if cgst is not None:
        lines.append(f"CGST: {cgst}")
    if sgst is not None:
        lines.append(f"SGST: {sgst}")
    if igst is not None:
        lines.append(f"IGST: {igst}")
    if total is not None:
        lines.append(f"Total Amount: {total}")
    return "\n".join(lines)


def generate_synthetic_document_suite() -> list[SyntheticDocumentCase]:
    """Generate 35 synthetic business documents spanning all 10 types and edge cases."""
    cases: list[SyntheticDocumentCase] = []

    clean_specs: list[tuple[str, DocumentType, str, dict[str, Any]]] = [
        (
            "TAX INVOICE / SALES INVOICE",
            DocumentType.SALES_INVOICE,
            "sales_inv_01.pdf",
            {
                "doc_no": "SINV-2026-001",
                "doc_date": "2026-11-01",
                "due_date": "2026-12-01",
                "gstin": "27AAACA1234A1Z5",
                "pan": "AAACA1234A",
                "items": [("Cloud Accounting License", "998314", "2", "5000.00", "10000.00")],
                "taxable": "10000.00",
                "cgst": "900.00",
                "sgst": "900.00",
                "total": "11800.00",
            },
        ),
        (
            "SALES INVOICE",
            DocumentType.SALES_INVOICE,
            "sales_inv_02_igst.pdf",
            {
                "doc_no": "SINV-2026-002",
                "doc_date": "2026-11-02",
                "due_date": "2026-12-02",
                "gstin": "29AAACB5678B1Z2",
                "pan": "AAACB5678B",
                "items": [
                    ("Industrial Sensor X", "902610", "3", "1000.00", "3000.00"),
                    ("Installation Service", "998719", "1", "2000.00", "2000.00"),
                ],
                "taxable": "5000.00",
                "igst": "900.00",
                "total": "5900.00",
            },
        ),
        (
            "PURCHASE INVOICE",
            DocumentType.PURCHASE_INVOICE,
            "purchase_inv_01.pdf",
            {
                "doc_no": "PINV-2026-101",
                "doc_date": "2026-11-03",
                "due_date": "2026-12-03",
                "gstin": "27AAACC9012C1Z9",
                "pan": "AAACC9012C",
                "items": [
                    ("Steel Rods 12mm", "721420", "10", "500.00", "5000.00"),
                    ("Copper Wire Roll", "740811", "4", "1250.00", "5000.00"),
                    ("Packing Crates", "441510", "5", "200.00", "1000.00"),
                ],
                "taxable": "11000.00",
                "cgst": "990.00",
                "sgst": "990.00",
                "total": "12980.00",
            },
        ),
        (
            "VENDOR INVOICE - PURCHASE INVOICE",
            DocumentType.PURCHASE_INVOICE,
            "purchase_inv_02.pdf",
            {
                "doc_no": "PINV-2026-102",
                "doc_date": "2026-11-04",
                "due_date": "2026-11-20",
                "gstin": "24AAACD4455D1Z1",
                "pan": "AAACD4455D",
                "items": [("ERP Consulting Hours", "998313", "10", "1500.00", "15000.00")],
                "taxable": "15000.00",
                "igst": "2700.00",
                "total": "17700.00",
            },
        ),
        (
            "PURCHASE ORDER",
            DocumentType.PURCHASE_ORDER,
            "po_01.pdf",
            {
                "doc_no": "PO-2026-201",
                "doc_date": "2026-11-05",
                "due_date": "2026-11-25",
                "gstin": "27AAACE1122E1Z4",
                "pan": "AAACE1122E",
                "items": [("CNC Spindle Motor", "850152", "2", "12000.00", "24000.00")],
                "taxable": "24000.00",
                "cgst": "2160.00",
                "sgst": "2160.00",
                "total": "28320.00",
            },
        ),
        (
            "PURCHASE ORDER",
            DocumentType.PURCHASE_ORDER,
            "po_02.pdf",
            {
                "doc_no": "PO-2026-202",
                "doc_date": "2026-11-06",
                "due_date": "2026-12-06",
                "gstin": "33AAACF3344F1Z8",
                "pan": "AAACF3344F",
                "items": [("Packaging Film", "392010", "20", "400.00", "8000.00")],
                "taxable": "8000.00",
                "igst": "1440.00",
                "total": "9440.00",
            },
        ),
        (
            "SALES ORDER",
            DocumentType.SALES_ORDER,
            "so_01.pdf",
            {
                "doc_no": "SO-2026-301",
                "doc_date": "2026-11-07",
                "due_date": "2026-12-07",
                "gstin": "27AAACG5566G1Z3",
                "pan": "AAACG5566G",
                "items": [("Automation Controller", "853710", "4", "7500.00", "30000.00")],
                "taxable": "30000.00",
                "cgst": "2700.00",
                "sgst": "2700.00",
                "total": "35400.00",
            },
        ),
        (
            "SALES ORDER CONFIRMATION",
            DocumentType.SALES_ORDER,
            "so_02.pdf",
            {
                "doc_no": "SO-2026-302",
                "doc_date": "2026-11-08",
                "due_date": "2026-12-08",
                "gstin": "07AAACH7788H1Z7",
                "pan": "AAACH7788H",
                "items": [("HMI Display Panel", "852852", "2", "9000.00", "18000.00")],
                "taxable": "18000.00",
                "igst": "3240.00",
                "total": "21240.00",
            },
        ),
        (
            "DEBIT NOTE",
            DocumentType.DEBIT_NOTE,
            "dn_01.pdf",
            {
                "doc_no": "DN-2026-401",
                "doc_date": "2026-11-09",
                "due_date": "2026-11-30",
                "gstin": "27AAACI9900I1Z2",
                "pan": "AAACI9900I",
                "items": [("Freight Surcharge Adjustment", "996511", "1", "2000.00", "2000.00")],
                "taxable": "2000.00",
                "cgst": "180.00",
                "sgst": "180.00",
                "total": "2360.00",
            },
        ),
        (
            "CREDIT NOTE",
            DocumentType.CREDIT_NOTE,
            "cn_01.pdf",
            {
                "doc_no": "CN-2026-501",
                "doc_date": "2026-11-10",
                "due_date": "2026-11-30",
                "gstin": "27AAACJ1122J1Z6",
                "pan": "AAACJ1122J",
                "items": [("Returned Damaged Valves", "848180", "2", "1500.00", "3000.00")],
                "taxable": "3000.00",
                "cgst": "270.00",
                "sgst": "270.00",
                "total": "3540.00",
            },
        ),
        (
            "E-WAY BILL",
            DocumentType.E_WAY_BILL,
            "eway_01.pdf",
            {
                "doc_no": "EWB-88100234",
                "doc_date": "2026-11-11",
                "due_date": "2026-11-14",
                "gstin": "27AAACK2233K1Z1",
                "pan": "AAACK2233K",
                "items": [("Copper Busbar Assembly", "740710", "5", "4000.00", "20000.00")],
                "taxable": "20000.00",
                "igst": "3600.00",
                "total": "23600.00",
                "extra": ["Transporter ID: 27AAACT1234A1Z1", "Vehicle No: MH12AB1234"],
            },
        ),
        (
            "BANK STATEMENT",
            DocumentType.BANK_STATEMENT,
            "bank_stmt_01.pdf",
            {
                "doc_no": "STMT-2026-11-A",
                "doc_date": "2026-11-12",
                "due_date": None,
                "gstin": "27AAACL3344L1Z5",
                "pan": "AAACL3344L",
                "items": [],
                "taxable": "45000.00",
                "total": "45000.00",
                "extra": [
                    "IFSC: HDFC0000123",
                    "Opening Balance: 40000.00",
                    "Closing Balance: 45000.00",
                ],
            },
        ),
        (
            "BANK STATEMENT OF ACCOUNT",
            DocumentType.BANK_STATEMENT,
            "bank_stmt_02.pdf",
            {
                "doc_no": "STMT-2026-11-B",
                "doc_date": "2026-11-13",
                "due_date": None,
                "gstin": "27AAACM4455M1Z8",
                "pan": "AAACM4455M",
                "items": [],
                "taxable": "92500.00",
                "total": "92500.00",
                "extra": [
                    "IFSC: ICIC0000456",
                    "Opening Balance: 80000.00",
                    "Closing Balance: 92500.00",
                ],
            },
        ),
        (
            "WORK ORDER",
            DocumentType.WORK_ORDER,
            "wo_01.pdf",
            {
                "doc_no": "WO-2026-701",
                "doc_date": "2026-11-14",
                "due_date": "2026-12-14",
                "gstin": "27AAACN5566N1Z2",
                "pan": "AAACN5566N",
                "items": [("Panel Wiring Fabrication", "998873", "1", "12000.00", "12000.00")],
                "taxable": "12000.00",
                "cgst": "1080.00",
                "sgst": "1080.00",
                "total": "14160.00",
            },
        ),
        (
            "EXPENSE RECEIPT",
            DocumentType.EXPENSE_RECEIPT,
            "exp_01.pdf",
            {
                "doc_no": "RCP-2026-801",
                "doc_date": "2026-11-15",
                "due_date": "2026-11-15",
                "gstin": "27AAACO6677O1Z4",
                "pan": "AAACO6677O",
                "items": [("Airport Cab Travel", "996412", "1", "850.00", "850.00")],
                "taxable": "850.00",
                "total": "850.00",
            },
        ),
    ]

    for idx, (header, dtype, fname, spec) in enumerate(clean_specs, start=1):
        text = _build_invoice_text(
            header=header,
            doc_no=spec["doc_no"],
            doc_date=spec["doc_date"],
            due_date=spec["due_date"],
            supplier_name=f"Supplier Entity {idx} Pvt Ltd",
            customer_name="FinPilot Customer Ops",
            gstin=spec["gstin"],
            pan=spec["pan"],
            billing_addr="12 Nariman Point, Mumbai 400021",
            shipping_addr="Plot 45 MIDC, Pune 411019",
            items=spec["items"],
            taxable=spec["taxable"],
            cgst=spec.get("cgst"),
            sgst=spec.get("sgst"),
            igst=spec.get("igst"),
            total=spec["total"],
            extra_lines=spec.get("extra"),
        )
        cases.append(
            SyntheticDocumentCase(
                case_id=f"clean-{idx:02d}",
                category="clean_pdf",
                filename=fname,
                content_type="application/pdf",
                file_bytes=_render_text_to_pdf_bytes(text),
                ocr_ground_truth_text=text,
                expected_type=dtype,
                expected_fields={
                    "document_number": spec["doc_no"],
                    "document_date": spec["doc_date"],
                    "gstin": spec["gstin"],
                    "pan": spec["pan"],
                    "total_amount": spec["total"],
                },
                expected_error_codes=set(),
            )
        )

    # 5 Scanned PDFs (image-only PDF pages -> PyMuPDF raster fallback + OpenCV + OCR)
    scanned_types = [
        (DocumentType.SALES_INVOICE, "TAX INVOICE - SALES INVOICE", "SCAN-SINV-01"),
        (DocumentType.PURCHASE_INVOICE, "PURCHASE INVOICE", "SCAN-PINV-02"),
        (DocumentType.PURCHASE_ORDER, "PURCHASE ORDER", "SCAN-PO-03"),
        (DocumentType.CREDIT_NOTE, "CREDIT NOTE", "SCAN-CN-04"),
        (DocumentType.WORK_ORDER, "WORK ORDER", "SCAN-WO-05"),
    ]
    for idx, (dtype, header, doc_no) in enumerate(scanned_types, start=16):
        text = _build_invoice_text(
            header=header,
            doc_no=doc_no,
            doc_date="2026-11-16",
            due_date="2026-12-16",
            supplier_name=f"Scanned Vendor {idx} LLP",
            customer_name="FinPilot Ops Ltd",
            gstin="27AAACP1111P1Z5",
            pan="AAACP1111P",
            billing_addr="10 MG Road, Bengaluru",
            shipping_addr="10 MG Road, Bengaluru",
            items=[("Scanned Item Service", "998314", "2", "1000.00", "2000.00")],
            taxable="2000.00",
            cgst="180.00",
            sgst="180.00",
            total="2360.00",
        )
        cases.append(
            SyntheticDocumentCase(
                case_id=f"scanned-{idx:02d}",
                category="scanned_pdf",
                filename=f"scanned_{idx}.pdf",
                content_type="application/pdf",
                file_bytes=_render_scanned_pdf_bytes(text),
                ocr_ground_truth_text=text,
                expected_type=dtype,
                expected_fields={
                    "document_number": doc_no,
                    "document_date": "2026-11-16",
                    "gstin": "27AAACP1111P1Z5",
                    "pan": "AAACP1111P",
                    "total_amount": "2360.00",
                },
                expected_error_codes=set(),
                ocr_confidence=0.89,
            )
        )

    # 5 Low-quality / noisy / skewed / low-contrast images
    for idx in range(21, 26):
        doc_no = f"IMG-INV-{idx}"
        text = _build_invoice_text(
            header="PURCHASE INVOICE",
            doc_no=doc_no,
            doc_date="2026-11-17",
            due_date="2026-12-17",
            supplier_name=f"Noisy Scan Vendor {idx}",
            customer_name="FinPilot Ops Ltd",
            gstin="27AAACQ2222Q1Z3",
            pan="AAACQ2222Q",
            billing_addr="Andheri East, Mumbai",
            shipping_addr="Andheri East, Mumbai",
            items=[("Hardware Spares", "848310", "5", "400.00", "2000.00")],
            taxable="2000.00",
            igst="360.00",
            total="2360.00",
        )
        png_bytes = _render_text_to_png_bytes(
            text,
            blur_ksize=11,
            noise_sigma=10.0,
            skew_deg=2.5,
            low_contrast=True,
        )
        cases.append(
            SyntheticDocumentCase(
                case_id=f"lowimg-{idx:02d}",
                category="low_quality_image",
                filename=f"low_quality_{idx}.png",
                content_type="image/png",
                file_bytes=png_bytes,
                ocr_ground_truth_text=text,
                expected_type=DocumentType.PURCHASE_INVOICE,
                expected_fields={
                    "document_number": doc_no,
                    "document_date": "2026-11-17",
                    "gstin": "27AAACQ2222Q1Z3",
                    "pan": "AAACQ2222Q",
                    "total_amount": "2360.00",
                },
                expected_error_codes={"LOW_IMAGE_QUALITY"},
                ocr_confidence=0.72,
            )
        )

    # 3 Missing fields cases (missing document_number, missing document_date, missing total_amount)
    missing_specs = [
        ("missing-docno-26", "SALES INVOICE", "", "2026-11-18", "1180.00"),
        ("missing-date-27", "SALES INVOICE", "MISS-DATE-27", "", "1180.00"),
        ("missing-total-28", "EXPENSE RECEIPT", "MISS-TOT-28", "2026-11-18", None),
    ]
    for cid, hdr, dno, ddate, tot in missing_specs:
        text = _build_invoice_text(
            header=hdr,
            doc_no=dno,
            doc_date=ddate,
            due_date=None,
            supplier_name="Sparse Vendor Co",
            customer_name="FinPilot Ops Ltd",
            gstin="27AAACR3333R1Z1",
            pan="AAACR3333R",
            billing_addr="Pune",
            shipping_addr="Pune",
            items=[("Misc Item", "998314", "1", "1000.00", "1000.00")] if tot else [],
            taxable="1000.00" if tot else None,
            cgst="90.00" if tot else None,
            sgst="90.00" if tot else None,
            total=tot,
        )
        cases.append(
            SyntheticDocumentCase(
                case_id=cid,
                category="missing_fields",
                filename=f"{cid}.pdf",
                content_type="application/pdf",
                file_bytes=_render_text_to_pdf_bytes(text),
                ocr_ground_truth_text=text,
                expected_type=(
                    DocumentType.EXPENSE_RECEIPT if "EXPENSE" in hdr else DocumentType.SALES_INVOICE
                ),
                expected_fields={
                    "document_number": dno or None,
                    "document_date": ddate or None,
                    "total_amount": tot,
                },
                expected_error_codes={"MISSING_REQUIRED_FIELD"},
            )
        )

    # 2 Incorrect GSTIN cases
    for idx, bad_gstin in ((29, "BADGSTIN1234"), (30, "99AAACS4444S1Z5")):
        doc_no = f"BADGST-{idx}"
        text = _build_invoice_text(
            header="PURCHASE INVOICE",
            doc_no=doc_no,
            doc_date="2026-11-19",
            due_date="2026-12-19",
            supplier_name="Invalid Tax ID Vendor",
            customer_name="FinPilot Ops Ltd",
            gstin=bad_gstin,
            pan="AAACS4444S",
            billing_addr="Delhi",
            shipping_addr="Delhi",
            items=[("Office Chairs", "940130", "2", "3000.00", "6000.00")],
            taxable="6000.00",
            igst="1080.00",
            total="7080.00",
        )
        cases.append(
            SyntheticDocumentCase(
                case_id=f"bad-gstin-{idx}",
                category="incorrect_gstin",
                filename=f"bad_gstin_{idx}.pdf",
                content_type="application/pdf",
                file_bytes=_render_text_to_pdf_bytes(text),
                ocr_ground_truth_text=text,
                expected_type=DocumentType.PURCHASE_INVOICE,
                expected_fields={
                    "document_number": doc_no,
                    "gstin": bad_gstin,
                    "total_amount": "7080.00",
                },
                expected_error_codes={"INVALID_GSTIN"},
            )
        )

    # 2 Duplicate invoices (1 exact duplicate of sales_inv_01, 1 semantic duplicate with diff file)
    dup1_text = cases[0].ocr_ground_truth_text
    cases.append(
        SyntheticDocumentCase(
            case_id="dup-exact-31",
            category="duplicate_invoice",
            filename="sales_inv_01_copy.pdf",
            content_type="application/pdf",
            file_bytes=cases[0].file_bytes,
            ocr_ground_truth_text=dup1_text,
            expected_type=DocumentType.SALES_INVOICE,
            expected_fields={"document_number": "SINV-2026-001", "total_amount": "11800.00"},
            expected_error_codes={"DUPLICATE_DOCUMENT"},
        )
    )
    dup2_text = dup1_text + "\nDuplicate Reprint Copy"
    cases.append(
        SyntheticDocumentCase(
            case_id="dup-semantic-32",
            category="duplicate_invoice",
            filename="sales_inv_01_reprint.pdf",
            content_type="application/pdf",
            file_bytes=_render_text_to_pdf_bytes(dup2_text),
            ocr_ground_truth_text=dup2_text,
            expected_type=DocumentType.SALES_INVOICE,
            expected_fields={"document_number": "SINV-2026-001", "total_amount": "11800.00"},
            expected_error_codes={"DUPLICATE_DOCUMENT"},
        )
    )

    # 3 Invalid totals & tax split mismatches
    invalid_total_specs = [
        (
            "bad-total-33",
            [("Consulting Fee", "998311", "2", "5000.00", "10000.00")],
            "10000.00",
            "900.00",
            "900.00",
            None,
            "15000.00",  # should be 11800.00
            {"INVALID_TOTAL_MISMATCH"},
        ),
        (
            "bad-line-34",
            [("Server Rack", "853810", "3", "4000.00", "9000.00")],  # 3*4000 != 9000
            "9000.00",
            "810.00",
            "810.00",
            None,
            "10620.00",
            {"LINE_ARITHMETIC_MISMATCH", "SUBTOTAL_MISMATCH", "INVALID_TOTAL_MISMATCH"},
        ),
        (
            "bad-tax-split-35",
            [("Network Switch", "851762", "1", "10000.00", "10000.00")],
            "10000.00",
            "900.00",
            "900.00",
            "1800.00",  # Mixed CGST/SGST + IGST
            "13600.00",
            {"INVALID_TAX_SPLIT"},
        ),
    ]
    for cid, items, taxable, cgst, sgst, igst, total, err_codes in invalid_total_specs:
        text = _build_invoice_text(
            header="SALES INVOICE",
            doc_no=cid.upper(),
            doc_date="2026-11-20",
            due_date="2026-12-20",
            supplier_name="Arithmetic Check Corp",
            customer_name="FinPilot Ops Ltd",
            gstin="27AAACT5555T1Z9",
            pan="AAACT5555T",
            billing_addr="Mumbai",
            shipping_addr="Mumbai",
            items=items,
            taxable=taxable,
            cgst=cgst,
            sgst=sgst,
            igst=igst,
            total=total,
        )
        cases.append(
            SyntheticDocumentCase(
                case_id=cid,
                category="invalid_totals",
                filename=f"{cid}.pdf",
                content_type="application/pdf",
                file_bytes=_render_text_to_pdf_bytes(text),
                ocr_ground_truth_text=text,
                expected_type=DocumentType.SALES_INVOICE,
                expected_fields={"document_number": cid.upper(), "total_amount": total},
                expected_error_codes=err_codes,
            )
        )

    assert len(cases) == 35
    return cases
