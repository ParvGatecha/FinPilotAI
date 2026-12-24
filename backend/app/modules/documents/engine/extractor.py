"""Document classification, deterministic grounded extraction, and field evidence builder."""

from __future__ import annotations

import inspect
import logging
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from app.core.exceptions import AppError
from app.core.financial import to_decimal
from app.modules.documents.engine.llm_provider import LLMExtractor
from app.modules.documents.models import DocumentType
from app.modules.documents.schemas import (
    ExtractedDocumentData,
    ExtractedLineItem,
    FieldEvidence,
    PartyInfo,
)

logger = logging.getLogger("finpilot.documents.extractor")

_CLASSIFICATION_RULES: list[tuple[DocumentType, list[tuple[str, float]]]] = [
    (
        DocumentType.E_WAY_BILL,
        [
            ("e-way bill", 0.55),
            ("eway bill", 0.55),
            ("ewb no", 0.4),
            ("vehicle no", 0.2),
            ("transporter id", 0.25),
        ],
    ),
    (
        DocumentType.BANK_STATEMENT,
        [
            ("bank statement", 0.6),
            ("statement of account", 0.5),
            ("opening balance", 0.35),
            ("closing balance", 0.35),
            ("ifsc", 0.2),
        ],
    ),
    (
        DocumentType.CREDIT_NOTE,
        [
            ("credit note", 0.65),
            ("credit memo", 0.55),
            ("original invoice", 0.2),
        ],
    ),
    (
        DocumentType.DEBIT_NOTE,
        [
            ("debit note", 0.65),
            ("debit memo", 0.55),
            ("original invoice", 0.15),
        ],
    ),
    (
        DocumentType.PURCHASE_ORDER,
        [
            ("purchase order", 0.65),
            ("p.o. no", 0.4),
            ("po number", 0.4),
            ("po no", 0.35),
            ("deliver to", 0.15),
        ],
    ),
    (
        DocumentType.SALES_ORDER,
        [
            ("sales order", 0.65),
            ("s.o. no", 0.4),
            ("so number", 0.4),
            ("so no", 0.35),
            ("order confirmation", 0.25),
        ],
    ),
    (
        DocumentType.WORK_ORDER,
        [
            ("work order", 0.65),
            ("job work order", 0.65),
            ("wo number", 0.4),
            ("wo no", 0.35),
            ("scope of work", 0.25),
        ],
    ),
    (
        DocumentType.EXPENSE_RECEIPT,
        [
            ("expense receipt", 0.65),
            ("payment receipt", 0.45),
            ("cash receipt", 0.55),
            ("receipt no", 0.4),
            ("paid via", 0.25),
        ],
    ),
    (
        DocumentType.PURCHASE_INVOICE,
        [
            ("purchase invoice", 0.7),
            ("vendor invoice", 0.6),
            ("vendor bill", 0.55),
            ("supplier invoice", 0.55),
            ("bill no", 0.2),
        ],
    ),
    (
        DocumentType.SALES_INVOICE,
        [
            ("sales invoice", 0.7),
            ("tax invoice", 0.55),
            ("original for recipient", 0.35),
            ("duplicate for transporter", 0.35),
            ("invoice no", 0.25),
            ("bill to", 0.15),
        ],
    ),
]

_GSTIN_CAPTURE = re.compile(r"\b([0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z]Z[0-9A-Z])\b", re.I)
_ANY_GSTIN_LABEL = re.compile(
    r"(?:GSTIN(?:/UIN)?|GST\s*No\.?|GST\s*ID)\s*[:#-]?\s*([A-Z0-9]{8,20})", re.I
)
_PAN_CAPTURE = re.compile(r"\b([A-Z]{5}[0-9]{4}[A-Z])\b")
_ANY_PAN_LABEL = re.compile(r"(?:PAN(?:\s*No\.?)?)\s*[:#-]?\s*([A-Z0-9]{8,15})", re.I)
_DATE_CAPTURE = (
    r"([0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{2}[/-][0-9]{2}[/-][0-9]{4}"
    r"|[0-9]{1,2}[\s-][A-Za-z]{3,9}[\s-][0-9]{2,4})"
)


def classify_document(text: str, filename: str = "") -> tuple[DocumentType, float]:
    """Classify business document into one of 10 supported document types."""
    lowered = text.lower()
    fname = filename.lower()
    scores: dict[DocumentType, float] = {}

    for doc_type, signals in _CLASSIFICATION_RULES:
        score = 0.0
        for phrase, weight in signals:
            if phrase in lowered:
                score += weight
        slug_words = doc_type.value.replace("_", " ")
        if slug_words in fname or doc_type.value in fname:
            score += 0.25
        if score > 0:
            scores[doc_type] = min(0.99, round(score, 3))

    if not scores:
        return DocumentType.UNKNOWN, 0.0

    best_type, best_score = max(scores.items(), key=lambda kv: kv[1])
    return best_type, best_score


def _parse_date_str(raw: str | None) -> date | None:
    if not raw:
        return None
    cleaned = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", raw.replace(",", " ").strip(), flags=re.I)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    for fmt in (
        "%Y-%m-%d",
        "%Y/%m/%d",
        "%d/%m/%Y",
        "%d-%m-%Y",
        "%d %b %Y",
        "%d %B %Y",
        "%d-%b-%Y",
        "%d-%B-%Y",
        "%d-%b-%y",
        "%d-%B-%y",
        "%d %b %y",
        "%d/%b/%Y",
        "%d.%m.%Y",
    ):
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    return None


def _parse_decimal_str(raw: str | None) -> Decimal | None:
    if not raw:
        return None
    cleaned = (
        raw.replace(",", "")
        .replace("INR", "")
        .replace("Rs.", "")
        .replace("₹", "")
        .replace("ī", "")
        .strip()
    )
    if not cleaned:
        return None
    try:
        return to_decimal(cleaned)
    except Exception:
        return None


def _find_evidence(
    field_value: Any,
    *,
    source: str,
    page_blocks: list[dict[str, Any]],
    fallback_snippet: str | None = None,
    confidence: float = 0.9,
) -> FieldEvidence:
    if field_value is None or field_value == "":
        return FieldEvidence(
            value=None,
            confidence=0.0,
            source="missing",
            needs_review=True,
            reason="Field not detected in document.",
        )

    needle = str(field_value).strip().lower()
    for blk in page_blocks:
        blk_text = str(blk.get("text") or "")
        if needle and needle in blk_text.lower():
            return FieldEvidence(
                value=str(field_value) if isinstance(field_value, (Decimal, date)) else field_value,
                confidence=confidence,
                source=source,  # type: ignore[arg-type]
                page=int(blk.get("page", 1)),
                snippet=blk_text[:220],
                bbox=blk.get("bbox"),
                needs_review=confidence < 0.75,
            )

    return FieldEvidence(
        value=str(field_value) if isinstance(field_value, (Decimal, date)) else field_value,
        confidence=round(min(confidence, 0.8), 3),
        source=source,  # type: ignore[arg-type]
        page=1,
        snippet=fallback_snippet[:220] if fallback_snippet else None,
        needs_review=confidence < 0.75,
    )


def _match_first(text: str, patterns: list[str]) -> tuple[str | None, str | None]:
    for pat in patterns:
        match = re.search(pat, text, re.I | re.M)
        if match:
            val = match.group(1).strip()
            if val:
                line_start = text.rfind("\n", 0, match.start()) + 1
                line_end = text.find("\n", match.end())
                snippet = text[line_start : len(text) if line_end == -1 else line_end].strip()
                return val, snippet
    return None, None


def _extract_line_items(text: str) -> list[ExtractedLineItem]:
    items: list[ExtractedLineItem] = []
    # Match structured pipe-delimited or space-columnar rows:
    # Desc | HSN | Qty | Rate | Taxable | Total
    pipe_pattern = re.compile(
        r"^[ \t]*(?:ITEM\s*:\s*)?([A-Za-z0-9][A-Za-z0-9 \t\-/&(),.:]{2,140}?)[ \t]*\|[ \t]*"
        r"([0-9]{4,8}|-)[ \t]*\|[ \t]*"
        r"([0-9]+(?:\.[0-9]+)?)[ \t]*\|[ \t]*"
        r"([0-9,]+(?:\.[0-9]+)?)[ \t]*\|[ \t]*"
        r"([0-9,]+(?:\.[0-9]+)?)"
        r"(?:[ \t]*\|[ \t]*([0-9,]+(?:\.[0-9]+)?))?[ \t]*$",
        re.M | re.I,
    )
    for m in pipe_pattern.finditer(text):
        desc = m.group(1).strip()
        hsn = None if m.group(2) == "-" else m.group(2).strip()
        qty = _parse_decimal_str(m.group(3))
        unit_price = _parse_decimal_str(m.group(4))
        taxable = _parse_decimal_str(m.group(5))
        line_total = _parse_decimal_str(m.group(6)) if m.group(6) else taxable
        items.append(
            ExtractedLineItem(
                description=desc,
                hsn_sac=hsn,
                quantity=qty,
                unit_price=unit_price,
                taxable_amount=taxable,
                line_total=line_total,
            )
        )
    if items:
        return items

    # Fallback: TallyPrime multi-line / multi-cell item rows.
    # Bound to first page's items section so duplicate copies don't repeat items.
    section_match = re.search(
        r"Description\s+of\s+Goods[\s\S]{0,160}?(?:\bNo\.|\bHSN/SAC|\bAmount)\b", text, re.I
    )
    search_start = section_match.end() if section_match else 0
    end_candidates: list[int] = []
    for pat in (
        r"\bAmount\s+Chargeable\b",
        r"\bHSN/SAC\s+(?:Taxable|Total|IGST|CGST)\b",
        r"\bThis\s+is\s+a\s+Computer\s+Generated\s+Invoice\b",
    ):
        found = re.search(pat, text[search_start:], re.I)
        if found is not None:
            end_candidates.append(found.start())
    search_end = search_start + min(end_candidates) if end_candidates else len(text)
    body = text[search_start:search_end]
    body = re.sub(
        r"^(?:\s*(?:per|Rate|Quantity|HSN/SAC|Amount|No\.|Sl)\s*\r?\n)+",
        "",
        body,
        flags=re.I,
    )

    charge_re = re.compile(
        r"^\s*(FREIGHT(?:\s+OUTWARD|\s+INWARD)?|PACKING(?:\s+CHARGES?)?|SHIPPING(?:\s+CHARGES?)?|"
        r"HANDLING(?:\s+CHARGES?)?|LOADING(?:\s+CHARGES?)?|INSURANCE(?:\s+CHARGES?)?)\s+"
        r"(?:INR|Rs\.?|₹|ī)?\s*([0-9,]+\.[0-9]{2,4})\s*$",
        re.M | re.I,
    )
    tax_stop_re = re.compile(
        r"^(?:FREIGHT|PACKING|SHIPPING|HANDLING|LOADING|INSURANCE|"
        r"(?:OUTPUT|INPUT)?\s*(?:IGST|CGST|SGST|UGST)|TOTAL\b)",
        re.I,
    )

    # Pattern A (forward columns): <HSN> <Qty> <Unit> <Rate> <Unit> <Amount>
    tally_tail_re = re.compile(
        r"\b([0-9]{4,8})\s+([0-9,]+(?:\.[0-9]+)?)\s+([A-Za-z.]{1,12})\s+"
        r"([0-9,]+\.[0-9]{2,4})\s+[A-Za-z.]{1,12}\s+([0-9,]+\.[0-9]{2,4})\b"
    )
    # Pattern B (reversed PyMuPDF block order): <Amount> <Unit> <Rate> <Qty> <Unit> <HSN>
    tally_rev_re = re.compile(
        r"\b([0-9,]+\.[0-9]{2,4})\s+([A-Za-z.]{1,12})\s+"
        r"([0-9,]+\.[0-9]{2,4})\s+([0-9,]+(?:\.[0-9]+)?)\s+\2\s+([0-9]{4,8})\b"
    )

    rev_matches = list(tally_rev_re.finditer(body))
    if rev_matches:
        prev_end = 0
        for idx_m, m in enumerate(rev_matches):
            raw_desc = body[prev_end : m.start()]
            # Capture optional sub-description line right after HSN (e.g., model/part code)
            next_start = (
                rev_matches[idx_m + 1].start() if idx_m + 1 < len(rev_matches) else len(body)
            )
            after_chunk = body[m.end() : next_start]
            sub_lines: list[str] = []
            consumed_after = 0
            for ln in after_chunk.splitlines(keepends=True):
                stripped = ln.strip()
                if not stripped:
                    consumed_after += len(ln)
                    continue
                if tax_stop_re.match(stripped) or re.match(r"^[0-9,]+\.[0-9]{2}$", stripped):
                    break
                sub_lines.append(stripped)
                consumed_after += len(ln)
                if len(sub_lines) >= 2:
                    break
            prev_end = m.end() + consumed_after

            cleaned_desc = re.sub(r"^\s*\d{1,3}\s+", "", raw_desc)
            cleaned_desc = re.sub(r"\s+", " ", cleaned_desc).strip()
            if sub_lines:
                cleaned_desc = f"{cleaned_desc} {' '.join(sub_lines)}".strip()
            desc = cleaned_desc[:160] if cleaned_desc else f"Item HSN {m.group(5)}"
            taxable = _parse_decimal_str(m.group(1))
            items.append(
                ExtractedLineItem(
                    description=desc,
                    hsn_sac=m.group(5),
                    quantity=_parse_decimal_str(m.group(4)),
                    unit_price=_parse_decimal_str(m.group(3)),
                    taxable_amount=taxable,
                    line_total=taxable,
                )
            )
    else:
        prev_end = 0
        for m in tally_tail_re.finditer(body):
            raw_desc = body[prev_end : m.start()]
            prev_end = m.end()
            cleaned_desc = re.sub(r"^\s*\d{1,3}\s+", "", raw_desc)
            cleaned_desc = re.sub(r"\s+", " ", cleaned_desc).strip()
            desc = cleaned_desc[:160] if cleaned_desc else f"Item HSN {m.group(1)}"
            taxable = _parse_decimal_str(m.group(5))
            items.append(
                ExtractedLineItem(
                    description=desc,
                    hsn_sac=m.group(1),
                    quantity=_parse_decimal_str(m.group(2)),
                    unit_price=_parse_decimal_str(m.group(4)),
                    taxable_amount=taxable,
                    line_total=taxable,
                )
            )

    if items:
        seen_charges: set[str] = set()
        for cm in charge_re.finditer(body):
            charge_desc = re.sub(r"\s+", " ", cm.group(1).strip())
            charge_amt = _parse_decimal_str(cm.group(2))
            if (
                charge_amt is not None
                and charge_amt > Decimal("0")
                and charge_desc.lower() not in seen_charges
            ):
                seen_charges.add(charge_desc.lower())
                items.append(
                    ExtractedLineItem(
                        description=charge_desc,
                        hsn_sac=None,
                        quantity=Decimal("1"),
                        unit_price=charge_amt,
                        taxable_amount=charge_amt,
                        line_total=charge_amt,
                    )
                )
    return items


def _extract_tally_party_details(
    text: str, *, header_regex: str
) -> tuple[str | None, str | None, str | None, str | None]:
    """Extract party name, GSTIN, address, and snippet from a TallyPrime stacked party block."""
    match = re.search(header_regex, text, re.I)
    if not match:
        return None, None, None, None
    tail = re.sub(
        r"\b(GSTIN/UIN|State\s+Name)\s*\r?\n\s*:",
        r"\1 :",
        text[match.end() :],
        flags=re.I,
    )
    lines: list[str] = []
    for raw_line in tail.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            if lines:
                break
            continue
        lines.append(stripped)
        if len(lines) >= 16:
            break
    if not lines:
        return None, None, None, None

    stop_labels = (
        "consignee",
        "buyer",
        "dispatch",
        "delivery",
        "terms of",
        "sl no",
        "description of goods",
    )
    name = lines[0]
    if any(name.lower().startswith(lbl) for lbl in stop_labels):
        return None, None, None, None

    gstin: str | None = None
    addr_lines: list[str] = []
    for line in lines[1:]:
        low = line.lower()
        if any(low.startswith(lbl) for lbl in stop_labels):
            break
        gstin_m = _ANY_GSTIN_LABEL.search(line)
        if gstin_m:
            gstin = gstin_m.group(1).strip().upper()
            continue
        if low.startswith("state name"):
            continue
        addr_lines.append(line)

    address = ", ".join(addr_lines)[:200] if addr_lines else None
    return name[:120], gstin, address, f"{match.group(0).strip()} {name}"


def _extract_tally_supplier_fallback(text: str, *, customer_name: str | None) -> str | None:
    """Recover seller/supplier name from TallyPrime top block or 'for <COMPANY>' signatory."""
    sig_match = re.search(
        r"^[ \t]*for[ \t]+([A-Z0-9][A-Za-z0-9 \t&.,()-]{3,120})[ \t]*$", text, re.M
    )
    if sig_match:
        candidate = sig_match.group(1).strip()
        if not customer_name or candidate.lower() != customer_name.strip().lower():
            return candidate

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for idx, line in enumerate(lines):
        if _ANY_GSTIN_LABEL.search(line):
            for back in range(idx - 1, max(-1, idx - 6), -1):
                cand = lines[back]
                low = cand.lower()
                if any(
                    tok in low
                    for tok in (
                        "tax invoice",
                        "ack no",
                        "ack date",
                        "irn",
                        "e-way",
                        "buyer",
                        "consignee",
                        "plot no",
                        "sector",
                        "road",
                    )
                ):
                    continue
                if re.search(
                    r"(?:PVT|LTD|LLP|INC|ENTERPRISES|SOLUTIONS|TRADERS|CORP)", cand, re.I
                ) and (not customer_name or cand.lower() != customer_name.strip().lower()):
                    return cand[:120]
    return None


def extract_deterministic(
    *,
    text: str,
    filename: str,
    page_blocks: list[dict[str, Any]],
    source_label: str,
    ocr_confidence: float = 1.0,
) -> tuple[DocumentType, float, ExtractedDocumentData, dict[str, FieldEvidence]]:
    """Deterministically extract structured fields and ground every field with evidence."""
    doc_type, class_conf = classify_document(text, filename=filename)

    doc_no, doc_no_snip = _match_first(
        text,
        [
            r"(?:Invoice\s*No|Document\s*No|Bill\s*No|PO\s*No|SO\s*No|WO\s*No|Credit\s*Note\s*No|Debit\s*Note\s*No|EWB\s*No|Receipt\s*No|Statement\s*No)\s*[:#-]\s*([A-Z0-9][A-Z0-9/_-]{2,40})",
            r"(?:^|\n)\s*(?:Invoice\s*No\.?|Document\s*No\.?|Bill\s*No\.?|Credit\s*Note\s*No\.?|Debit\s*Note\s*No\.?)\s*\r?\n\s*([A-Z0-9][A-Z0-9/_-]{2,40})",
        ],
    )
    raw_doc_date, doc_date_snip = _match_first(
        text,
        [
            rf"(?:Document\s*Date|Invoice\s*Date|PO\s*Date|Order\s*Date|Note\s*Date|Statement\s*Date|Receipt\s*Date|Date)\s*[:#-]\s*{_DATE_CAPTURE}",
            rf"(?:^|\n)\s*Dated?\s*\r?\n\s*{_DATE_CAPTURE}",
        ],
    )
    raw_due_date, due_date_snip = _match_first(
        text,
        [
            rf"(?:Due\s*Date|Payment\s*Due)\s*(?:[:#-]\s*|\r?\n\s*){_DATE_CAPTURE}",
        ],
    )
    payment_terms, terms_snip = _match_first(
        text,
        [
            r"(?:Mode/Terms\s*of\s*Payment|Payment\s*Terms|Terms)\s*[:#-]\s*([^\n\r]{2,80})",
            r"(?:^|\n)\s*(?:Mode/Terms\s*of\s*Payment|Payment\s*Terms)\s*\r?\n\s*([^\n\r]{2,80})",
        ],
    )

    sup_name, sup_name_snip = _match_first(
        text,
        [
            r"(?:Supplier(?:\s*Name)?|Vendor(?:\s*Name)?|From|Merchant|Bank)\s*[:#-]\s*([^\n\r]{2,120})"
        ],
    )
    sup_gstin, sup_gstin_snip = _match_first(
        text,
        [r"(?:Supplier\s*GSTIN|Vendor\s*GSTIN|Seller\s*GSTIN)\s*[:#-]\s*([A-Z0-9]{8,20})"],
    )
    sup_pan, _ = _match_first(
        text,
        [r"(?:Supplier\s*PAN|Vendor\s*PAN|Seller\s*PAN)\s*[:#-]\s*([A-Z0-9]{8,15})"],
    )
    sup_addr, _ = _match_first(
        text,
        [r"(?:Supplier\s*Address|Vendor\s*Address)\s*[:#-]\s*([^\n\r]{4,200})"],
    )

    cust_name, cust_name_snip = _match_first(
        text,
        [
            r"(?:Customer(?:\s*Name)?|Buyer(?:\s*Name)?|Bill\s*To|Account\s*Holder)\s*[:#-]\s*([^\n\r]{2,120})"
        ],
    )
    cust_gstin, _ = _match_first(
        text,
        [r"(?:Customer\s*GSTIN|Buyer\s*GSTIN)\s*[:#-]\s*([A-Z0-9]{8,20})"],
    )
    cust_pan, _ = _match_first(
        text,
        [r"(?:Customer\s*PAN|Buyer\s*PAN)\s*[:#-]\s*([A-Z0-9]{8,15})"],
    )

    billing_addr, bill_snip = _match_first(
        text,
        [r"(?:Billing\s*Address)\s*[:#-]\s*([^\n\r]{4,200})"],
    )
    shipping_addr, ship_snip = _match_first(
        text,
        [r"(?:Shipping\s*Address|Delivery\s*Address)\s*[:#-]\s*([^\n\r]{4,200})"],
    )

    if not cust_name or not cust_gstin or not billing_addr:
        buyer_name, buyer_gstin, buyer_addr, buyer_snip = _extract_tally_party_details(
            text, header_regex=r"(?:Buyer\s*\(\s*Bill\s*to\s*\)|Consignee\s*\(\s*Ship\s*to\s*\))"
        )
        if not cust_name and buyer_name:
            cust_name, cust_name_snip = buyer_name, buyer_snip
        if not cust_gstin and buyer_gstin:
            cust_gstin = buyer_gstin
        if not billing_addr and buyer_addr:
            billing_addr, bill_snip = buyer_addr, buyer_addr

    if not shipping_addr:
        _, _, cons_addr, _ = _extract_tally_party_details(
            text, header_regex=r"Consignee\s*\(\s*Ship\s*to\s*\)"
        )
        if cons_addr:
            shipping_addr, ship_snip = cons_addr, cons_addr

    if not sup_name:
        tally_sup = _extract_tally_supplier_fallback(text, customer_name=cust_name)
        if tally_sup:
            sup_name, sup_name_snip = tally_sup, tally_sup

    # Generic GSTIN & PAN fallbacks (preserves invalid format if explicitly labeled!)
    primary_gstin = sup_gstin
    gstin_snip = sup_gstin_snip
    if not primary_gstin:
        labeled_gstin = _ANY_GSTIN_LABEL.search(text)
        if labeled_gstin:
            primary_gstin = labeled_gstin.group(1).strip().upper()
            gstin_snip = labeled_gstin.group(0)
        else:
            valid_gstins = _GSTIN_CAPTURE.findall(text)
            if valid_gstins:
                primary_gstin = valid_gstins[0].upper()

    primary_pan = sup_pan
    if not primary_pan:
        labeled_pan = _ANY_PAN_LABEL.search(text)
        if labeled_pan:
            primary_pan = labeled_pan.group(1).strip().upper()
        else:
            valid_pans = _PAN_CAPTURE.findall(text)
            if valid_pans:
                primary_pan = valid_pans[0].upper()

    raw_taxable, taxable_snip = _match_first(
        text,
        [
            r"(?:Taxable\s*(?:Amount|Value)|Subtotal)\s*[:#-]\s*(?:INR|Rs\.?|₹|ī)?\s*([0-9,]+(?:\.[0-9]{1,4})?)"
        ],
    )
    raw_cgst, cgst_snip = _match_first(
        text,
        [
            r"(?:CGST(?:\s*@\s*[0-9.]+%)?)\s*[:#-]\s*(?:INR|Rs\.?|₹|ī)?\s*([0-9,]+(?:\.[0-9]{1,4})?)",
            r"(?:^|\n)\s*CGST(?:\s*@\s*[0-9.]+%)?\s+(?:INR|Rs\.?|₹|ī)?\s*([0-9,]+\.[0-9]{2,4})\b",
        ],
    )
    raw_sgst, sgst_snip = _match_first(
        text,
        [
            r"(?:SGST(?:\s*@\s*[0-9.]+%)?)\s*[:#-]\s*(?:INR|Rs\.?|₹|ī)?\s*([0-9,]+(?:\.[0-9]{1,4})?)",
            r"(?:^|\n)\s*SGST(?:\s*@\s*[0-9.]+%)?\s+(?:INR|Rs\.?|₹|ī)?\s*([0-9,]+\.[0-9]{2,4})\b",
        ],
    )
    raw_igst, igst_snip = _match_first(
        text,
        [
            r"(?:IGST(?:\s*@\s*[0-9.]+%)?)\s*[:#-]\s*(?:INR|Rs\.?|₹|ī)?\s*([0-9,]+(?:\.[0-9]{1,4})?)",
            r"(?:^|\n)\s*IGST(?:\s*@\s*[0-9.]+%)?\s+(?:INR|Rs\.?|₹|ī)?\s*([0-9,]+\.[0-9]{2,4})\b",
        ],
    )
    raw_total, total_snip = _match_first(
        text,
        [
            r"(?:Grand\s*Total|Total\s*Amount|Invoice\s*Total|Net\s*Payable|Closing\s*Balance|Total)\s*[:#-]\s*(?:INR|Rs\.?|₹|ī)?\s*([0-9,]+(?:\.[0-9]{1,4})?)",
            r"(?:Grand\s*Total|Total(?:\s+[0-9,]+(?:\.[0-9]+)?\s*[A-Za-z.]{1,12})?)\s*(?:INR|Rs\.?|₹|ī)\s*([0-9,]+(?:\.[0-9]{1,4})?)",
            r"(?:^|\n)\s*Total\s*\r?\n\s*[^\w\s.,-]{0,3}\s*([0-9,]+\.[0-9]{2,4})\s*\r?\n\s*[0-9,]+\s+[A-Za-z.]{1,12}\b",
            r"Total\s+[0-9,]+(?:\.[0-9]+)?\s*[A-Za-z.]{1,12}\s*(?:INR|Rs\.?|₹|ī|[^\w\s.,-])?\s*([0-9,]+\.[0-9]{2,4})",
        ],
    )

    line_items = _extract_line_items(text)
    doc_date = _parse_date_str(raw_doc_date)
    due_date = _parse_date_str(raw_due_date)
    taxable_amount = _parse_decimal_str(raw_taxable)
    cgst_amount = _parse_decimal_str(raw_cgst)
    sgst_amount = _parse_decimal_str(raw_sgst)
    igst_amount = _parse_decimal_str(raw_igst)
    total_amount = _parse_decimal_str(raw_total)

    # TallyPrime HSN Summary total row fallback:
    # forward `<taxable> <cgst> <sgst> <tax>` or reversed `<tax> <sgst> <cgst> <taxable>`
    hsn_total_4 = re.search(
        r"^\s*Total\s+([0-9,]+\.[0-9]{2})\s+([0-9,]+\.[0-9]{2})\s+"
        r"([0-9,]+\.[0-9]{2})\s+([0-9,]+\.[0-9]{2})\s*$",
        text,
        re.M | re.I,
    )
    if hsn_total_4:
        nums4 = [_parse_decimal_str(hsn_total_4.group(i)) for i in range(1, 5)]
        if all(n is not None for n in nums4):
            a, b, c, d = nums4  # type: ignore[misc]
            if a is not None and b is not None and c is not None and d is not None:
                if abs((b + c) - d) <= Decimal("0.05"):
                    if taxable_amount is None:
                        taxable_amount, taxable_snip = a, hsn_total_4.group(0)
                    if cgst_amount is None:
                        cgst_amount, cgst_snip = b, hsn_total_4.group(0)
                    if sgst_amount is None:
                        sgst_amount, sgst_snip = c, hsn_total_4.group(0)
                elif abs((b + c) - a) <= Decimal("0.05"):
                    if taxable_amount is None:
                        taxable_amount, taxable_snip = d, hsn_total_4.group(0)
                    if cgst_amount is None:
                        cgst_amount, cgst_snip = c, hsn_total_4.group(0)
                    if sgst_amount is None:
                        sgst_amount, sgst_snip = b, hsn_total_4.group(0)

    # TallyPrime HSN Summary 3-number IGST row (forward or reversed columns)
    hsn_total_3 = re.search(
        r"^\s*Total\s+([0-9,]+\.[0-9]{2})\s+([0-9,]+\.[0-9]{2})\s+([0-9,]+\.[0-9]{2})\s*$",
        text,
        re.M | re.I,
    )
    if hsn_total_3 and (taxable_amount is None or igst_amount is None):
        n1 = _parse_decimal_str(hsn_total_3.group(1))
        n2 = _parse_decimal_str(hsn_total_3.group(2))
        n3 = _parse_decimal_str(hsn_total_3.group(3))
        if n1 is not None and n2 is not None and n3 is not None:
            if n2 == n3 and n1 > n2:
                if taxable_amount is None:
                    taxable_amount, taxable_snip = n1, hsn_total_3.group(0)
                if igst_amount is None:
                    igst_amount, igst_snip = n2, hsn_total_3.group(0)
            elif n1 == n2 and n3 > n2:
                if taxable_amount is None:
                    taxable_amount, taxable_snip = n3, hsn_total_3.group(0)
                if igst_amount is None:
                    igst_amount, igst_snip = n2, hsn_total_3.group(0)

    if taxable_amount is None and line_items:
        item_taxables = [it.taxable_amount for it in line_items if it.taxable_amount is not None]
        if item_taxables:
            taxable_amount = sum(item_taxables, Decimal("0.00"))
            taxable_snip = "sum(line_items)"

    extracted = ExtractedDocumentData(
        document_number=doc_no,
        document_date=doc_date,
        supplier=PartyInfo(
            name=sup_name,
            gstin=(
                sup_gstin
                or (
                    primary_gstin
                    if (
                        primary_gstin
                        and (not cust_gstin or primary_gstin.upper() != cust_gstin.upper())
                    )
                    else None
                )
            ),
            pan=sup_pan or primary_pan,
            address=sup_addr,
        ),
        customer=PartyInfo(
            name=cust_name,
            gstin=cust_gstin,
            pan=cust_pan,
            address=billing_addr,
        ),
        gstin=primary_gstin,
        pan=primary_pan,
        billing_address=billing_addr,
        shipping_address=shipping_addr,
        line_items=line_items,
        taxable_amount=taxable_amount,
        cgst_amount=cgst_amount,
        sgst_amount=sgst_amount,
        igst_amount=igst_amount,
        total_amount=total_amount,
        payment_terms=payment_terms,
        due_date=due_date,
    )

    base_conf = round(0.95 * ocr_confidence, 3)
    evidence_specs: list[tuple[str, Any, str | None]] = [
        ("document_number", doc_no, doc_no_snip),
        ("document_date", doc_date, doc_date_snip),
        ("supplier.name", sup_name, sup_name_snip),
        ("customer.name", cust_name, cust_name_snip),
        ("gstin", primary_gstin, gstin_snip),
        ("pan", primary_pan, None),
        ("billing_address", billing_addr, bill_snip),
        ("shipping_address", shipping_addr, ship_snip),
        ("taxable_amount", taxable_amount, taxable_snip),
        ("cgst_amount", cgst_amount, cgst_snip),
        ("sgst_amount", sgst_amount, sgst_snip),
        ("igst_amount", igst_amount, igst_snip),
        ("total_amount", total_amount, total_snip),
        ("payment_terms", payment_terms, terms_snip),
        ("due_date", due_date, due_date_snip),
    ]
    evidence = {
        key: _find_evidence(
            val,
            source=source_label,
            page_blocks=page_blocks,
            fallback_snippet=snip,
            confidence=base_conf,
        )
        for key, val, snip in evidence_specs
    }

    return doc_type, class_conf, extracted, evidence


def ground_llm_extraction(
    *,
    llm_raw: dict[str, Any],
    source_text: str,
    page_blocks: list[dict[str, Any]],
    ocr_confidence: float = 1.0,
) -> tuple[DocumentType, float, ExtractedDocumentData, dict[str, FieldEvidence]]:
    """Validate LLM output against Pydantic schema and ground values in source text.

    Any scalar string/number invented by the LLM that cannot be grounded in source_text
    is nulled out and flagged for human review.
    """
    payload = dict(llm_raw)
    if payload.get("supplier") is None:
        payload["supplier"] = {}
    if payload.get("customer") is None:
        payload["customer"] = {}
    if payload.get("line_items") is None:
        payload["line_items"] = []

    for date_key in ("document_date", "due_date"):
        raw_d = payload.get(date_key)
        if isinstance(raw_d, str) and raw_d.strip():
            parsed_d = _parse_date_str(raw_d)
            if parsed_d is not None:
                payload[date_key] = parsed_d.isoformat()

    normalized_text = source_text.lower().replace(",", "")
    collapsed_text = re.sub(r"[\s,:-]+", " ", normalized_text)
    compact_alnum_text = re.sub(r"[\s/-]+", "", normalized_text)
    source_decimals: list[Decimal] = []
    for tok in re.findall(r"[0-9][0-9,]*(?:\.[0-9]+)?", source_text):
        try:
            source_decimals.append(Decimal(tok.replace(",", "")))
        except InvalidOperation:
            continue

    def _is_grounded(
        val: Any,
        *,
        relax_whitespace: bool = False,
        relax_separators: bool = False,
    ) -> bool:
        if val is None or val == "":
            return False
        if not normalized_text:
            # Pure vision extraction with no OCR text available
            return True
        s = str(val).strip().lower().replace(",", "")
        if s in normalized_text:
            return True
        if relax_whitespace:
            collapsed_val = re.sub(r"[\s,:-]+", " ", s).strip()
            if collapsed_val and collapsed_val in collapsed_text:
                return True
        if relax_separators:
            alnum_val = re.sub(r"[\s/-]+", "", s).strip()
            if alnum_val and alnum_val in compact_alnum_text:
                return True
        return False

    def _is_money_grounded(val: Any) -> bool:
        if val is None or val == "":
            return False
        if _is_grounded(val):
            return True
        if not normalized_text:
            return True
        try:
            target = Decimal(str(val).strip().replace(",", ""))
        except InvalidOperation:
            return False
        return any(src == target for src in source_decimals)

    # Ground scalar fields strictly while tolerating minor OCR spacing/separator splits.
    for key in ("document_number", "gstin", "pan"):
        if payload.get(key) and not _is_grounded(payload[key], relax_separators=True):
            payload[key] = None
    for key in ("payment_terms", "billing_address", "shipping_address"):
        if payload.get(key) and not _is_grounded(payload[key], relax_whitespace=True):
            payload[key] = None

    for party_key in ("supplier", "customer"):
        party = payload.get(party_key)
        if isinstance(party, dict):
            for id_key in ("gstin", "pan"):
                if party.get(id_key) and not _is_grounded(party[id_key], relax_separators=True):
                    party[id_key] = None

    if not payload.get("gstin"):
        sup_g = (payload.get("supplier") or {}).get("gstin")
        cust_g = (payload.get("customer") or {}).get("gstin")
        payload["gstin"] = sup_g or cust_g

    money_keys = (
        "taxable_amount",
        "cgst_amount",
        "sgst_amount",
        "igst_amount",
        "total_amount",
    )
    for money_key in money_keys:
        if payload.get(money_key) is not None and not _is_money_grounded(payload[money_key]):
            payload[money_key] = None

    raw_type = str(payload.get("document_type") or "unknown").strip().lower()
    try:
        doc_type = DocumentType(raw_type)
    except ValueError:
        doc_type = DocumentType.UNKNOWN

    try:
        raw_conf = float(payload.get("classification_confidence") or 0.85)
    except (TypeError, ValueError):
        raw_conf = 0.85
    if raw_conf > 1.0:
        raw_conf = raw_conf / 100.0
    class_conf = max(0.0, min(1.0, round(raw_conf, 3)))

    extracted = ExtractedDocumentData.model_validate(payload)

    conf = round(0.9 * ocr_confidence, 3)
    llm_fields: list[tuple[str, Any]] = [
        ("document_number", extracted.document_number),
        ("document_date", extracted.document_date),
        ("supplier.name", extracted.supplier.name),
        ("customer.name", extracted.customer.name),
        ("gstin", extracted.gstin),
        ("pan", extracted.pan),
        ("billing_address", extracted.billing_address),
        ("shipping_address", extracted.shipping_address),
        ("taxable_amount", extracted.taxable_amount),
        ("cgst_amount", extracted.cgst_amount),
        ("sgst_amount", extracted.sgst_amount),
        ("igst_amount", extracted.igst_amount),
        ("total_amount", extracted.total_amount),
        ("payment_terms", extracted.payment_terms),
        ("due_date", extracted.due_date),
    ]
    evidence = {
        key: _find_evidence(val, source="llm", page_blocks=page_blocks, confidence=conf)
        for key, val in llm_fields
    }
    return doc_type, class_conf, extracted, evidence


def resolve_invoice_type_by_own_gstin(
    *,
    doc_type: DocumentType,
    class_conf: float,
    extracted: ExtractedDocumentData,
    own_gstins: list[str] | None,
) -> tuple[DocumentType, float]:
    """Compare supplier vs customer GSTIN against tenant own GSTINs to disambiguate direction."""
    if not own_gstins or doc_type not in (
        DocumentType.SALES_INVOICE,
        DocumentType.PURCHASE_INVOICE,
        DocumentType.UNKNOWN,
    ):
        return doc_type, class_conf

    own_set = {g.strip().upper() for g in own_gstins if g and g.strip()}
    if not own_set:
        return doc_type, class_conf

    sup_gstin = (extracted.supplier.gstin or "").strip().upper()
    cust_gstin = (extracted.customer.gstin or "").strip().upper()
    sup_is_own = bool(sup_gstin and sup_gstin in own_set)
    cust_is_own = bool(cust_gstin and cust_gstin in own_set)

    if sup_is_own and not cust_is_own:
        return DocumentType.SALES_INVOICE, max(class_conf, 0.96)
    if cust_is_own and not sup_is_own:
        return DocumentType.PURCHASE_INVOICE, max(class_conf, 0.96)
    return doc_type, class_conf


def run_extraction(
    *,
    text: str,
    filename: str,
    page_blocks: list[dict[str, Any]],
    source_label: str,
    ocr_confidence: float,
    llm_extractor: LLMExtractor | None = None,
    page_images: list[bytes] | None = None,
    own_gstins: list[str] | None = None,
) -> tuple[DocumentType, float, ExtractedDocumentData, dict[str, FieldEvidence]]:
    """Run configurable LLM extraction (with grounded validation) or deterministic fallback."""
    doc_type: DocumentType
    class_conf: float
    extracted: ExtractedDocumentData
    evidence: dict[str, FieldEvidence]

    if llm_extractor is not None:
        try:
            sig = inspect.signature(llm_extractor.extract_structured)
            kwargs: dict[str, Any] = {"document_text": text, "filename": filename}
            if "page_images" in sig.parameters:
                kwargs["page_images"] = page_images
            if "own_gstins" in sig.parameters:
                kwargs["own_gstins"] = own_gstins
            raw_llm = llm_extractor.extract_structured(**kwargs)
            doc_type, class_conf, extracted, evidence = ground_llm_extraction(
                llm_raw=raw_llm,
                source_text=text,
                page_blocks=page_blocks,
                ocr_confidence=ocr_confidence,
            )
            # Hybrid gap-fill: recover grounded scalar fields or line items missed by the LLM.
            if text.strip():
                det_type, det_conf, det_data, det_ev = extract_deterministic(
                    text=text,
                    filename=filename,
                    page_blocks=page_blocks,
                    source_label=source_label,
                    ocr_confidence=ocr_confidence,
                )
                if doc_type == DocumentType.UNKNOWN and det_type != DocumentType.UNKNOWN:
                    doc_type = det_type
                    class_conf = max(class_conf, det_conf)
                for scalar_attr in (
                    "document_number",
                    "document_date",
                    "gstin",
                    "pan",
                    "billing_address",
                    "shipping_address",
                    "taxable_amount",
                    "cgst_amount",
                    "sgst_amount",
                    "igst_amount",
                    "total_amount",
                    "payment_terms",
                    "due_date",
                ):
                    if getattr(extracted, scalar_attr) is None:
                        det_val = getattr(det_data, scalar_attr)
                        if det_val is not None:
                            setattr(extracted, scalar_attr, det_val)
                            if scalar_attr in det_ev:
                                evidence[scalar_attr] = det_ev[scalar_attr]
                for party_attr in ("supplier", "customer"):
                    llm_party = getattr(extracted, party_attr)
                    det_party = getattr(det_data, party_attr)
                    for sub_attr in ("name", "gstin", "pan", "address"):
                        if getattr(llm_party, sub_attr) is None and getattr(det_party, sub_attr):
                            setattr(llm_party, sub_attr, getattr(det_party, sub_attr))
                            ev_key = f"{party_attr}.{sub_attr}"
                            if ev_key in det_ev:
                                evidence[ev_key] = det_ev[ev_key]
                if not extracted.line_items and det_data.line_items:
                    extracted.line_items = det_data.line_items

            doc_type, class_conf = resolve_invoice_type_by_own_gstin(
                doc_type=doc_type,
                class_conf=class_conf,
                extracted=extracted,
                own_gstins=own_gstins,
            )
            return doc_type, class_conf, extracted, evidence
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code
            if 400 <= status_code < 500 and status_code != 429:
                raise AppError(
                    message=(
                        f"LLM provider rejected extraction request ({status_code}). "
                        "Check LLM_API_KEY and LLM_MODEL."
                    ),
                    code="LLM_REQUEST_FAILED",
                    status_code=502,
                ) from exc
            logger.warning(
                "LLM extraction transient HTTP %s; falling back to deterministic extractor.",
                status_code,
            )
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning(
                "LLM extraction failed (%s); falling back to deterministic extractor.",
                exc,
            )

    doc_type, class_conf, extracted, evidence = extract_deterministic(
        text=text,
        filename=filename,
        page_blocks=page_blocks,
        source_label=source_label,
        ocr_confidence=ocr_confidence,
    )
    doc_type, class_conf = resolve_invoice_type_by_own_gstin(
        doc_type=doc_type,
        class_conf=class_conf,
        extracted=extracted,
        own_gstins=own_gstins,
    )
    return doc_type, class_conf, extracted, evidence
