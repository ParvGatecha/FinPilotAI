"""Configurable LLM structured extraction adapter with strict anti-hallucination rules."""

from __future__ import annotations

import base64
import json
import re
from typing import Any, Protocol

import httpx

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError
from app.modules.documents.models import DocumentType

LLM_EXTRACTION_SYSTEM_PROMPT = """You are an expert, strict Indian GST accounting extractor.
CRITICAL COMPLETENESS & GROUNDING RULES:
1. EXHAUSTIVE ITEM EXTRACTION: Scan EVERY page, EVERY table, and EVERY row end-to-end.
   - Extract EVERY SINGLE line item, product, service, BOQ entry, or fee row into `line_items`.
   - NEVER omit, skip, merge, truncate, or summarize items with "...", "etc.", or partial lists.
   - Watch for multi-page tables where headers repeat on page 2+, and merge multi-line item
     descriptions (model numbers, part codes, serial numbers, specs) into each row's `description`.
2. STRICT ANTI-HALLUCINATION:
   - Extract ONLY values explicitly present in the provided document text or page images.
   - NEVER invent or back-calculate missing GSTINs, PANs, dates, invoice numbers, or amounts.
   - If any scalar field or rate is genuinely absent or illegible, return null.
   - Plain numbers only for numeric fields (strip ₹, Rs., INR, commas, and units like NOS/KGS).
3. DATES: Format dates strictly as ISO YYYY-MM-DD (convert DD-Mon-YY, DD/MM/YYYY, DD.MM.YYYY).
4. SUPPLIER vs CUSTOMER DISAMBIGUATION:
   - Supplier/Seller/Issuer: Company on the letterhead, under 'From'/'Vendor'/'Supplier',
     or in 'for <Company Name>' signatory.
   - Customer/Buyer: Company under 'Buyer (Bill to)', 'Bill To', 'Sold To', or 'Consignee'.
   - Populate BOTH `supplier` and `customer` objects (`name`, `gstin`, `pan`, `address`, `email`).
   - Map `Bill To` / Buyer -> `billing_address`; `Ship To` / Consignee -> `shipping_address`.
   - Set top-level `gstin` and `pan` to Supplier GSTIN/PAN (or primary party if supplier lacks one).
5. TAXES, HSN/SAC & ADDITIONAL CHARGES:
   - Capture per-line `hsn_sac` (4-8 digits), `quantity`, `unit_price`, `taxable_amount`, and any
     per-line or header/HSN-summary CGST/SGST/IGST rates and amounts.
   - Include pre-tax charges inside the items section (Freight, Packing, Shipping, Handling,
     Loading, Insurance) as line items with `quantity: 1` and `unit_price = taxable_amount`.
   - Extract footer or HSN Summary totals into top-level `taxable_amount`, `cgst_amount`,
     `sgst_amount`, `igst_amount`, and `total_amount`.
6. DOCUMENT CLASSIFICATION (`document_type` must be one of the allowed enum values):
   - `sales_invoice`: Tax Invoice issued TO a buyer (or supplier GSTIN matches own GSTIN).
   - `purchase_invoice`: Vendor/Supplier bill received (or buyer GSTIN matches own GSTIN).
   - `credit_note` / `debit_note`: Credit Note / Debit Note referencing an original invoice.
   - `purchase_order` / `sales_order` / `work_order`: PO / SO / WO / Job Work / BOQ / Contract.
   - `e_way_bill` / `expense_receipt` / `bank_statement`: E-Way Bill, Receipt, Bank Statement.
7. Output valid JSON ONLY (no markdown prose or commentary) matching this schema:
   {
     "document_type": string,
     "classification_confidence": float,
     "document_number": string | null,
     "document_date": string | null,
     "supplier": {
       "name": string|null, "gstin": string|null, "pan": string|null,
       "address": string|null, "email": string|null, "phone": string|null
     },
     "customer": {
       "name": string|null, "gstin": string|null, "pan": string|null,
       "address": string|null, "email": string|null, "phone": string|null
     },
     "gstin": string | null,
     "pan": string | null,
     "billing_address": string | null,
     "shipping_address": string | null,
     "line_items": [
       {
         "description": string, "hsn_sac": string|null,
         "quantity": number|null, "unit_price": number|null,
         "taxable_amount": number|null, "cgst_rate": number|null,
         "cgst_amount": number|null, "sgst_rate": number|null,
         "sgst_amount": number|null, "igst_rate": number|null,
         "igst_amount": number|null, "line_total": number|null
       }
     ],
     "taxable_amount": number | null,
     "cgst_amount": number | null,
     "sgst_amount": number | null,
     "igst_amount": number | null,
     "total_amount": number | null,
     "payment_terms": string | null,
     "due_date": string | null
   }
"""


def _deduplicate_document_text(document_text: str) -> str:
    """Drop identical copy pages (Original/Duplicate/Triplicate) without dropping unique ones."""
    pages = [p.strip() for p in re.split(r"\n{2,}", document_text.strip()) if p.strip()]
    if len(pages) <= 1:
        return document_text
    seen: set[str] = set()
    unique_pages: list[str] = []
    for page in pages:
        normalized = re.sub(
            r"\((?:ORIGINAL FOR RECIPIENT|DUPLICATE FOR TRANSPORTER|TRIPLICATE FOR SUPPLIER)\)",
            "",
            page,
            flags=re.I,
        )
        # Hash/compare full normalized page so multi-page invoices sharing headers stay intact.
        sig = re.sub(r"\s+", " ", normalized).strip().lower()
        if sig and sig in seen:
            continue
        if sig:
            seen.add(sig)
        unique_pages.append(page)
    return "\n\n".join(unique_pages)


def _parse_llm_json(raw_text: str) -> dict[str, Any]:
    """Parse JSON from an LLM response, stripping optional markdown code fences."""
    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, re.I)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    if not cleaned.startswith("{"):
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("LLM structured response must be a JSON object.")
    return dict(parsed)


class LLMExtractor(Protocol):
    """Protocol for configurable LLM providers returning structured JSON dicts."""

    def extract_structured(
        self,
        *,
        document_text: str,
        filename: str,
        page_images: list[bytes] | None = None,
        own_gstins: list[str] | None = None,
    ) -> dict[str, Any]: ...


class HTTPLLMExtractor:
    """Configurable HTTP LLM client supporting OpenAI, OpenAI-compatible, Gemini, and Anthropic."""

    def __init__(
        self,
        settings: Settings | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._transport = transport

    def _ensure_api_key(self) -> str:
        if self.settings.llm_api_key:
            return self.settings.llm_api_key
        if self.settings.llm_provider == "openai_compatible" and self.settings.llm_base_url:
            # Local OpenAI-compatible endpoints (e.g., Ollama/LM Studio) may not require a key.
            return "local-no-key"
        raise AppError(
            message=(f"LLM provider '{self.settings.llm_provider}' requires LLM_API_KEY."),
            code="LLM_NOT_CONFIGURED",
            status_code=503,
        )

    def extract_structured(
        self,
        *,
        document_text: str,
        filename: str,
        page_images: list[bytes] | None = None,
        own_gstins: list[str] | None = None,
    ) -> dict[str, Any]:
        provider = self.settings.llm_provider
        api_key = self._ensure_api_key()
        allowed_types = [t.value for t in DocumentType if t != DocumentType.UNKNOWN]
        compact_text = _deduplicate_document_text(document_text)
        own_gstin_hint = (
            f"Organization's Own GSTIN(s): {own_gstins} "
            "(if Supplier GSTIN matches own GSTIN -> sales_invoice; "
            "if Buyer/Customer GSTIN matches own GSTIN -> purchase_invoice)\n"
            if own_gstins
            else ""
        )
        user_prompt = (
            f"Filename: {filename}\n"
            f"Allowed document_type values: {allowed_types}\n"
            f"{own_gstin_hint}"
            "Task: Extract ALL header fields, supplier & customer details, tax summary totals, "
            "and EVERY SINGLE row of line_items across ALL pages/images without omitting items.\n\n"
            f"Document Text:\n{compact_text[:60000]}"
        )
        encoded_images = [
            base64.b64encode(img).decode("ascii") for img in (page_images or [])[:8] if img
        ]

        with httpx.Client(
            timeout=httpx.Timeout(self.settings.llm_timeout_seconds),
            transport=self._transport,
        ) as client:
            if provider in ("openai", "openai_compatible"):
                base_url = (self.settings.llm_base_url or "https://api.openai.com/v1").rstrip("/")
                user_content: str | list[dict[str, Any]]
                if encoded_images:
                    user_content = [{"type": "text", "text": user_prompt}] + [
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/png;base64,{b64}"},
                        }
                        for b64 in encoded_images
                    ]
                else:
                    user_content = user_prompt
                resp = client.post(
                    f"{base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}"},
                    json={
                        "model": self.settings.llm_model,
                        "temperature": 0.0,
                        "response_format": {"type": "json_object"},
                        "messages": [
                            {"role": "system", "content": LLM_EXTRACTION_SYSTEM_PROMPT},
                            {"role": "user", "content": user_content},
                        ],
                    },
                )
                resp.raise_for_status()
                content = resp.json()["choices"][0]["message"]["content"]
                return _parse_llm_json(str(content))

            if provider == "gemini":
                base_url = (
                    self.settings.llm_base_url or "https://generativelanguage.googleapis.com/v1beta"
                ).rstrip("/")
                parts: list[dict[str, Any]] = [{"text": user_prompt}]
                for b64 in encoded_images:
                    parts.append({"inlineData": {"mimeType": "image/png", "data": b64}})
                candidate_models = [self.settings.llm_model]
                if self._transport is None and not self.settings.llm_base_url:
                    for fb in ("gemini-3.8-flash", "gemini-3.5-flash-lite"):
                        if fb not in candidate_models:
                            candidate_models.append(fb)

                last_exc: Exception | None = None
                for idx, model_name in enumerate(candidate_models):
                    try:
                        resp = client.post(
                            f"{base_url}/models/{model_name}:generateContent",
                            params={"key": api_key},
                            json={
                                "generationConfig": {
                                    "temperature": 0.0,
                                    "maxOutputTokens": 8192,
                                    "responseMimeType": "application/json",
                                },
                                "systemInstruction": {
                                    "parts": [{"text": LLM_EXTRACTION_SYSTEM_PROMPT}]
                                },
                                "contents": [{"parts": parts}],
                            },
                        )
                        if resp.status_code in (429, 503) and idx < len(candidate_models) - 1:
                            continue
                        resp.raise_for_status()
                        text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                        return _parse_llm_json(str(text))
                    except httpx.TimeoutException as exc:
                        last_exc = exc
                        if idx < len(candidate_models) - 1:
                            continue
                        raise
                if last_exc is not None:
                    raise last_exc

            if provider == "anthropic":
                base_url = (self.settings.llm_base_url or "https://api.anthropic.com/v1").rstrip(
                    "/"
                )
                anth_content: str | list[dict[str, Any]]
                if encoded_images:
                    anth_content = [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/png",
                                "data": b64,
                            },
                        }
                        for b64 in encoded_images
                    ] + [{"type": "text", "text": user_prompt}]
                else:
                    anth_content = user_prompt
                resp = client.post(
                    f"{base_url}/messages",
                    headers={
                        "x-api-key": api_key,
                        "anthropic-version": "2023-06-01",
                    },
                    json={
                        "model": self.settings.llm_model,
                        "max_tokens": 8192,
                        "temperature": 0.0,
                        "system": LLM_EXTRACTION_SYSTEM_PROMPT,
                        "messages": [{"role": "user", "content": anth_content}],
                    },
                )
                resp.raise_for_status()
                text = resp.json()["content"][0]["text"]
                return _parse_llm_json(str(text))

        raise AppError(
            message=f"Unsupported LLM provider: {provider}",
            code="UNSUPPORTED_LLM_PROVIDER",
            status_code=400,
        )
