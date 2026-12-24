"""Automated Excel/CSV journal entry preparation, ledger matching, and approval orchestration."""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

import httpx
import openpyxl
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.core.financial import round_money
from app.core.security import TenantContext
from app.modules.accounting.automation_service import _fuzzy_score, _resolve_tally_connection
from app.modules.accounting.models import (
    JournalBatchStatus,
    JournalDraftVoucher,
    JournalImportBatch,
    JournalImportRow,
    JournalMappingRule,
)
from app.modules.accounting.schemas import (
    JournalBatchConfigureRequest,
    JournalColumnMapping,
    JournalGenerateDraftsRequest,
    JournalImportBatchResponse,
    JournalMappingRuleCreate,
    JournalRowMappingsUpdateRequest,
    TallyChartOfAccountsResponse,
    TradeApprovalActionRequest,
)
from app.modules.audit.service import record_audit_log
from app.modules.integrations.models import (
    TallyCommandType,
    TallyConnection,
    TallyJobStatus,
    TallyMasterRecord,
    TallySyncJob,
    TallyVoucher,
    TallyVoucherPostingStatus,
    TallyVoucherType,
)
from app.modules.integrations.tally import service as tally_service
from app.modules.integrations.tally.schemas import (
    TallyReadJobRequest,
    TallyVoucherDraftCreate,
    TallyVoucherEntryInput,
)
from app.modules.organizations.service import verify_company_in_org
from app.modules.workflows import executor as wf_executor
from app.modules.workflows import service as wf_service
from app.modules.workflows.models import WorkflowDefinition, WorkflowStatus
from app.modules.workflows.schemas import (
    TaskTemplateItem,
    WorkflowDecisionRequest,
    WorkflowDefinitionCreate,
    WorkflowInstanceCreate,
    WorkflowRejectRequest,
)

HEADER_SYNONYMS: dict[str, tuple[str, ...]] = {
    "date": ("date", "voucher date", "txn date", "transaction date", "entry date", "posting date"),
    "reference": ("reference", "ref", "ref no", "voucher no", "vch no", "doc no", "voucher ref"),
    "description": (
        "description",
        "narration",
        "particulars",
        "remarks",
        "memo",
        "details",
        "expense head",
    ),
    "ledger": ("ledger", "ledger name", "account", "account name", "head", "category", "gl"),
    "debit": ("debit", "dr", "debit amount", "dr amount", "debit amt", "dr amt"),
    "credit": ("credit", "cr", "credit amount", "cr amount", "credit amt", "cr amt"),
    "amount": ("amount", "amt", "value", "total"),
    "dr_cr": ("dr/cr", "dr_cr", "drcr", "type", "side", "dc", "polarity"),
    "offset_ledger": (
        "offset ledger",
        "offset_ledger",
        "cash/bank",
        "cash_bank",
        "paid through",
        "payment mode",
        "bank/cash",
    ),
}

BUILTIN_EXPENSE_KEYWORDS: list[tuple[tuple[str, ...], tuple[str, ...]]] = [
    (
        ("electricity", "power bill", "mseb", "bescom", "tata power"),
        ("electricity expenses", "power & fuel", "electricity charges", "utilities"),
    ),
    (
        ("office rent", "rent for", "monthly rent", "lease rent", "godown rent"),
        ("rent expense", "office rent", "rent paid", "rent"),
    ),
    (
        ("internet", "broadband", "wifi", "jiofiber", "airtel", "telephone", "mobile bill"),
        ("telephone & internet", "internet expenses", "communication expenses", "telephone"),
    ),
    (
        (
            "uber",
            "ola",
            "flight",
            "airfare",
            "train",
            "taxi",
            "cab",
            "conveyance",
            "travel",
            "fuel",
        ),
        ("travelling expenses", "conveyance expenses", "travel & conveyance", "fuel expenses"),
    ),
    (
        ("stationery", "printing", "toner", "paper", "office supplies"),
        ("printing & stationery", "office expenses", "office supplies"),
    ),
    (
        ("repair", "maintenance", "amc", "servicing", "plumber", "electrician"),
        ("repairs & maintenance", "office maintenance", "maintenance expenses"),
    ),
    (
        ("bank charge", "neft charge", "rtgs charge", "sms alert", "cheque return"),
        ("bank charges", "bank commission"),
    ),
    (
        ("salary", "wages", "stipend", "payroll"),
        ("salaries & wages", "salary expense", "staff welfare"),
    ),
    (
        ("petty cash", "cash paid", "cash withdrawal", "by cash", "cash voucher"),
        ("petty cash", "cash", "cash-in-hand"),
    ),
    (
        ("courier", "postage", "bluedart", "delhivery", "dtdc", "fedex"),
        ("courier & postage", "postage & courier", "freight & forwarding"),
    ),
    (
        ("audit", "legal", "consultancy", "professional fee", "retainer", "ca fee"),
        ("professional fees", "legal & professional", "audit fees"),
    ),
    (
        ("tea", "coffee", "snack", "lunch", "refreshment", "staff welfare"),
        ("staff welfare", "tea & refreshments", "office expenses"),
    ),
]

EXCEL_EPOCH = date(1899, 12, 30)


class JournalLLMSuggester(Protocol):
    """Optional advisory ledger suggester. Outputs are suggestions only, never final entries."""

    def suggest_ledger(
        self,
        *,
        description: str,
        source_ledger: str | None,
        amount: str,
        side: str,
        available_ledgers: list[str],
    ) -> dict[str, Any]: ...


class HTTPJournalLLMSuggester:
    """Configurable HTTP LLM suggester honoring tenant LLM provider settings."""

    def __init__(
        self,
        settings: Settings | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._transport = transport

    def suggest_ledger(
        self,
        *,
        description: str,
        source_ledger: str | None,
        amount: str,
        side: str,
        available_ledgers: list[str],
    ) -> dict[str, Any]:
        if not self.settings.llm_api_key or not available_ledgers:
            return {"suggested_ledger": None, "confidence": 0.0, "reason": "llm_unavailable"}

        sys_prompt = (
            "You are an expert Indian TallyPrime chartered accountant assistant. "
            "Map each journal row (`description`, `source_ledger`, `side`, `amount`) to the "
            "single best matching ledger name from `chart_of_accounts` ONLY.\n"
            "Rules:\n"
            "1. Output ONLY a valid JSON object: "
            '{"suggested_ledger": string|null, "confidence": float, "reason": string}.\n'
            "2. `suggested_ledger` MUST match an exact string from `chart_of_accounts` (case and "
            "spelling verbatim), or be null if no ledger is a reasonable match.\n"
            "3. Match accounting synonyms carefully (e.g. 'Rent Expense' -> 'Office Rent', "
            "'Power/EB' -> 'Electricity Expenses', 'Broadband/Phone' -> 'Telephone & Internet', "
            "'Conveyance/Cab/Fuel' -> 'Travelling Expenses', 'Petty Cash/Bank' for offsets).\n"
            "4. Never invent ledgers absent from `chart_of_accounts` or alter amounts."
        )
        usr_prompt = json.dumps(
            {
                "description": description,
                "source_ledger": source_ledger,
                "amount": amount,
                "side": side,
                "chart_of_accounts": available_ledgers[:500],
            }
        )
        provider = self.settings.llm_provider
        from app.modules.documents.engine.llm_provider import _parse_llm_json

        with httpx.Client(
            timeout=httpx.Timeout(self.settings.llm_timeout_seconds),
            transport=self._transport,
        ) as client:
            if provider in ("openai", "openai_compatible"):
                base_url = (self.settings.llm_base_url or "https://api.openai.com/v1").rstrip("/")
                resp = client.post(
                    f"{base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self.settings.llm_api_key}"},
                    json={
                        "model": self.settings.llm_model,
                        "temperature": 0.0,
                        "response_format": {"type": "json_object"},
                        "messages": [
                            {"role": "system", "content": sys_prompt},
                            {"role": "user", "content": usr_prompt},
                        ],
                    },
                )
                resp.raise_for_status()
                return _parse_llm_json(str(resp.json()["choices"][0]["message"]["content"]))
            if provider == "gemini":
                base_url = (
                    self.settings.llm_base_url or "https://generativelanguage.googleapis.com/v1beta"
                ).rstrip("/")
                resp = client.post(
                    f"{base_url}/models/{self.settings.llm_model}:generateContent",
                    params={"key": self.settings.llm_api_key},
                    json={
                        "generationConfig": {
                            "temperature": 0.0,
                            "maxOutputTokens": 512,
                            "responseMimeType": "application/json",
                        },
                        "systemInstruction": {"parts": [{"text": sys_prompt}]},
                        "contents": [{"parts": [{"text": usr_prompt}]}],
                    },
                )
                resp.raise_for_status()
                text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                return _parse_llm_json(str(text))
            if provider == "anthropic":
                base_url = (self.settings.llm_base_url or "https://api.anthropic.com/v1").rstrip(
                    "/"
                )
                resp = client.post(
                    f"{base_url}/messages",
                    headers={
                        "x-api-key": self.settings.llm_api_key,
                        "anthropic-version": "2023-06-01",
                    },
                    json={
                        "model": self.settings.llm_model,
                        "max_tokens": 512,
                        "temperature": 0.0,
                        "system": sys_prompt,
                        "messages": [{"role": "user", "content": usr_prompt}],
                    },
                )
                resp.raise_for_status()
                text = resp.json()["content"][0]["text"]
                return _parse_llm_json(str(text))
        return {"suggested_ledger": None, "confidence": 0.0, "reason": "provider_unsupported"}


@dataclass
class ParsedTable:
    available_sheets: list[str]
    selected_sheet: str
    raw_rows: list[list[Any]]


def _stringify_cell(val: Any) -> Any:
    if val is None:
        return ""
    if isinstance(val, datetime):
        return val.date().isoformat()
    if isinstance(val, date):
        return val.isoformat()
    if isinstance(val, bool):
        return str(val)
    if isinstance(val, (int, Decimal)):
        return str(val)
    if isinstance(val, float):
        return format(Decimal(str(val)).normalize(), "f")
    return str(val).strip()


def _load_tabular_sheet(
    *,
    filename: str,
    file_bytes: bytes,
    requested_sheet: str | None = None,
) -> ParsedTable:
    lower = filename.lower()
    if lower.endswith((".xlsx", ".xlsm")):
        try:
            wb = openpyxl.load_workbook(
                io.BytesIO(file_bytes),
                data_only=True,
                read_only=True,
            )
        except Exception as exc:
            raise AppError(
                message=f"Unable to parse Excel workbook: {exc}",
                code="INVALID_EXCEL_FILE",
                status_code=422,
            ) from exc
        try:
            sheets = list(wb.sheetnames)
            if not sheets:
                raise AppError(
                    "Workbook has no worksheets.", code="EMPTY_WORKBOOK", status_code=422
                )
            sheet_name = requested_sheet or sheets[0]
            if sheet_name not in sheets:
                raise AppError(
                    message=f"Worksheet '{sheet_name}' not found. Available: {', '.join(sheets)}",
                    code="WORKSHEET_NOT_FOUND",
                    status_code=422,
                )
            ws = wb[sheet_name]
            rows: list[list[Any]] = []
            for row in ws.iter_rows(values_only=True):
                cleaned = [_stringify_cell(cell) for cell in row]
                while cleaned and cleaned[-1] == "":
                    cleaned.pop()
                if any(cell != "" for cell in cleaned):
                    rows.append(cleaned)
        finally:
            wb.close()
        if not rows:
            raise AppError("Selected worksheet contains no non-empty rows.", status_code=422)
        return ParsedTable(available_sheets=sheets, selected_sheet=sheet_name, raw_rows=rows)

    if lower.endswith(".csv"):
        decoded: str | None = None
        for encoding in ("utf-8-sig", "utf-8", "latin-1"):
            try:
                decoded = file_bytes.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if decoded is None:
            raise AppError("Unable to decode CSV file bytes.", status_code=422)
        reader = csv.reader(io.StringIO(decoded))
        csv_rows: list[list[Any]] = []
        for row in reader:
            cleaned = [c.strip() for c in row]
            if any(c != "" for c in cleaned):
                csv_rows.append(cleaned)
        if not csv_rows:
            raise AppError("CSV file contains no non-empty rows.", status_code=422)
        return ParsedTable(
            available_sheets=["CSV"],
            selected_sheet="CSV",
            raw_rows=csv_rows,
        )

    raise AppError(
        message="Unsupported file format. Upload .xlsx, .xlsm, or .csv.",
        code="UNSUPPORTED_SPREADSHEET_FORMAT",
        status_code=400,
    )


def _normalize_header_token(text: str) -> str:
    return re.sub(r"[\s_\-/]+", " ", text.strip().lower()).strip()


def _detect_header_row(
    raw_rows: list[list[Any]],
    *,
    override_index: int | None = None,
) -> tuple[int, list[str]]:
    if override_index is not None:
        if override_index < 0 or override_index >= len(raw_rows):
            raise AppError("header_row_index is out of bounds.", status_code=422)
        chosen_idx = override_index
    else:
        all_synonym_tokens = {
            _normalize_header_token(alias)
            for aliases in HEADER_SYNONYMS.values()
            for alias in aliases
        }
        chosen_idx = 0
        best_score = -1
        for idx, row in enumerate(raw_rows[:15]):
            non_empty = [str(c).strip() for c in row if str(c).strip()]
            if len(non_empty) < 2:
                continue
            hits = sum(
                1 for cell in non_empty if _normalize_header_token(cell) in all_synonym_tokens
            )
            # Prefer rows that contain header vocabulary and lack pure numeric strings
            text_cells = sum(1 for cell in non_empty if not re.fullmatch(r"[\d.,-]+", cell))
            score = hits * 10 + text_cells
            if hits > 0 and score > best_score:
                best_score = score
                chosen_idx = idx

    raw_header = raw_rows[chosen_idx]
    columns: list[str] = []
    seen: dict[str, int] = {}
    for pos, cell in enumerate(raw_header):
        base = str(cell).strip() or f"Column_{pos + 1}"
        count = seen.get(base, 0) + 1
        seen[base] = count
        columns.append(base if count == 1 else f"{base}_{count}")
    return chosen_idx, columns


def _infer_column_mapping(
    columns: list[str],
    override: JournalColumnMapping | dict[str, Any] | None = None,
) -> dict[str, str | None]:
    norm_to_col = {_normalize_header_token(c): c for c in columns}
    inferred: dict[str, str | None] = {key: None for key in HEADER_SYNONYMS}

    for field, aliases in HEADER_SYNONYMS.items():
        for alias in aliases:
            norm = _normalize_header_token(alias)
            if norm in norm_to_col:
                inferred[field] = norm_to_col[norm]
                break
        if inferred[field] is None:
            for norm_col, orig_col in norm_to_col.items():
                if any(_normalize_header_token(alias) == norm_col for alias in aliases):
                    inferred[field] = orig_col
                    break
                if field == "description" and any(
                    k in norm_col for k in ("narrat", "descript", "particul")
                ):
                    inferred[field] = orig_col
                    break
                if field == "ledger" and any(k in norm_col for k in ("ledger", "account", "head")):
                    inferred[field] = orig_col
                    break

    if override is not None:
        override_dict = (
            override.model_dump() if isinstance(override, JournalColumnMapping) else dict(override)
        )
        for field, val in override_dict.items():
            if field in inferred and val is not None:
                cleaned = str(val).strip()
                inferred[field] = cleaned or None
    return inferred


def _parse_date_cell(raw_val: Any) -> tuple[date | None, str | None]:
    if raw_val is None or str(raw_val).strip() == "":
        return None, "MISSING_DATE"
    if isinstance(raw_val, datetime):
        return raw_val.date(), None
    if isinstance(raw_val, date):
        return raw_val, None
    s = str(raw_val).strip()
    if re.fullmatch(r"\d{5}(?:\.0+)?", s):
        days = int(float(s))
        return EXCEL_EPOCH + timedelta(days=days), None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d", "%m/%d/%Y", "%d-%b-%Y"):
        try:
            return datetime.strptime(s, fmt).date(), None
        except ValueError:
            continue
    return None, "INVALID_DATE"


def _parse_decimal_cell(raw_val: Any) -> tuple[Decimal | None, str | None]:
    if raw_val is None:
        return Decimal("0.0000"), None
    s = str(raw_val).strip()
    if s == "" or s == "-":
        return Decimal("0.0000"), None
    cleaned = re.sub(r"[₹$,\s]|INR", "", s, flags=re.IGNORECASE)
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = f"-{cleaned[1:-1]}"
    try:
        dec = Decimal(cleaned)
    except InvalidOperation:
        return None, "INVALID_AMOUNT"
    if not dec.is_finite():
        return None, "INVALID_AMOUNT"
    return round_money(dec), None


def _match_rule(
    rule: JournalMappingRule,
    *,
    description: str,
    source_ledger: str,
) -> bool:
    candidates: list[str] = []
    if rule.match_field in ("description", "any"):
        candidates.append(description)
    if rule.match_field in ("source_ledger", "any"):
        candidates.append(source_ledger)
    for target in candidates:
        if not target:
            continue
        if rule.is_regex:
            try:
                if re.search(rule.pattern, target, re.IGNORECASE):
                    return True
            except re.error:
                continue
        elif rule.pattern.strip().lower() in target.lower():
            return True
    return False


def _match_row_ledger(
    *,
    source_ledger: str | None,
    description: str | None,
    amount_str: str,
    side: str,
    ledgers: list[TallyMasterRecord],
    org_rules: list[JournalMappingRule],
    use_llm_suggestions: bool,
    llm_suggester: JournalLLMSuggester | None,
    llm_call_budget: list[int],
) -> dict[str, Any]:
    ledgers_by_lower = {m.name.strip().lower(): m.name for m in ledgers}
    ledger_names = [m.name for m in ledgers]
    clean_source = (source_ledger or "").strip()
    clean_desc = (description or "").strip()

    # Tier 1: Exact match against Tally Chart of Accounts
    if clean_source and clean_source.lower() in ledgers_by_lower:
        matched_name = ledgers_by_lower[clean_source.lower()]
        return {
            "suggested_ledger": matched_name,
            "suggestion_confidence": 1.0,
            "suggestion_source": "exact",
            "final_ledger": matched_name,
            "mapping_status": "matched",
            "llm_suggestion": None,
            "has_invalid_source_ledger": False,
        }

    has_invalid_source = bool(clean_source)
    best_suggestion: str | None = None
    best_conf = 0.0
    best_source = "none"
    final_ledger: str | None = None
    mapping_status = "unmapped"
    llm_payload: dict[str, Any] | None = None

    # Tier 2: Organization saved deterministic rules
    for rule in org_rules:
        if not rule.is_active:
            continue
        target_exact = ledgers_by_lower.get(rule.target_ledger_name.strip().lower())
        if target_exact is None:
            continue
        if _match_rule(rule, description=clean_desc, source_ledger=clean_source):
            best_suggestion = target_exact
            best_conf = 0.95
            best_source = "rule"
            # Auto-apply rule only when source ledger was blank; invalid source waits for review
            if not has_invalid_source:
                final_ledger = target_exact
                mapping_status = "rule_mapped"
            break

    # Tier 3: Built-in deterministic expense/cash keyword rules
    if best_suggestion is None and clean_desc:
        desc_lower = clean_desc.lower()
        for triggers, candidates in BUILTIN_EXPENSE_KEYWORDS:
            if any(tok in desc_lower for tok in triggers):
                for cand in candidates:
                    if cand in ledgers_by_lower:
                        best_suggestion = ledgers_by_lower[cand]
                        best_conf = 0.85
                        best_source = "rule"
                        break
                    # Fuzzy keyword fallback against CoA
                    for lname_low, lname_orig in ledgers_by_lower.items():
                        if cand in lname_low or lname_low in cand:
                            best_suggestion = lname_orig
                            best_conf = 0.80
                            best_source = "rule"
                            break
                    if best_suggestion:
                        break
            if best_suggestion:
                break

    # Tier 4: Fuzzy matching against Tally Chart of Accounts
    if best_suggestion is None or has_invalid_source:
        fuzzy_best_name: str | None = None
        fuzzy_best_score = 0.0
        for lname in ledger_names:
            scores = []
            if clean_source:
                scores.append(_fuzzy_score(clean_source, lname))
            if clean_desc:
                desc_tokens = set(re.findall(r"[a-z0-9]+", clean_desc.lower()))
                ledger_tokens = set(re.findall(r"[a-z0-9]+", lname.lower()))
                overlap = (
                    len(desc_tokens & ledger_tokens) / max(len(ledger_tokens), 1)
                    if ledger_tokens
                    else 0.0
                )
                scores.append(max(_fuzzy_score(clean_desc, lname), overlap * 0.85))
            row_score = max(scores) if scores else 0.0
            if row_score > fuzzy_best_score:
                fuzzy_best_score = row_score
                fuzzy_best_name = lname
        if fuzzy_best_name and fuzzy_best_score >= 0.55 and fuzzy_best_score > best_conf:
            best_suggestion = fuzzy_best_name
            best_conf = round(fuzzy_best_score, 3)
            best_source = "fuzzy"

    # Tier 5: Optional LLM advisory suggestion (NEVER sets final_ledger)
    if (
        use_llm_suggestions
        and ledger_names
        and (best_suggestion is None or best_conf < 0.75)
        and llm_call_budget[0] > 0
    ):
        llm_call_budget[0] -= 1
        suggester = llm_suggester or HTTPJournalLLMSuggester()
        try:
            raw_llm = suggester.suggest_ledger(
                description=clean_desc,
                source_ledger=clean_source or None,
                amount=amount_str,
                side=side,
                available_ledgers=ledger_names,
            )
        except Exception as exc:
            raw_llm = {"suggested_ledger": None, "error": str(exc)}
        cand = str(raw_llm.get("suggested_ledger") or "").strip()
        valid_llm_target = ledgers_by_lower.get(cand.lower())
        llm_payload = {
            "raw_suggested_ledger": cand or None,
            "validated_tally_ledger": valid_llm_target,
            "confidence": float(raw_llm.get("confidence") or 0.0),
            "reason": raw_llm.get("reason"),
            "advisory_only": True,
        }
        if valid_llm_target and best_suggestion is None:
            best_suggestion = valid_llm_target
            best_conf = min(float(raw_llm.get("confidence") or 0.7), 0.9)
            best_source = "llm"

    if best_suggestion and mapping_status == "unmapped":
        mapping_status = "suggested"

    return {
        "suggested_ledger": best_suggestion,
        "suggestion_confidence": round(best_conf, 3),
        "suggestion_source": best_source,
        "final_ledger": final_ledger,
        "mapping_status": mapping_status,
        "llm_suggestion": llm_payload,
        "has_invalid_source_ledger": has_invalid_source,
    }


def _recompute_batch_validation_and_totals(
    db: Session,
    *,
    batch: JournalImportBatch,
    ledgers: list[TallyMasterRecord],
) -> None:
    rows = list(
        db.scalars(
            select(JournalImportRow)
            .where(
                JournalImportRow.batch_id == batch.id,
                JournalImportRow.organization_id == batch.organization_id,
            )
            .order_by(JournalImportRow.row_number.asc())
        ).all()
    )
    ledger_set = {m.name.strip().lower() for m in ledgers}

    debit_total = Decimal("0.0000")
    credit_total = Decimal("0.0000")
    valid_count = 0
    unmapped_count = 0
    error_count = 0
    dup_count = 0
    group_totals: dict[str, dict[str, Decimal]] = {}

    has_offset = bool(batch.default_offset_ledger) or any(r.offset_ledger for r in rows)
    for r in rows:
        if r.is_duplicate:
            dup_count += 1
        if r.is_excluded:
            continue

        issues = [
            iss
            for iss in r.validation_issues
            if iss.get("code")
            not in ("UNMAPPED_LEDGER", "INVALID_LEDGER_NAME", "MISSING_OFFSET_LEDGER")
        ]

        # Re-evaluate ledger validity against Tally Chart of Accounts
        if r.final_ledger:
            if r.final_ledger.strip().lower() not in ledger_set:
                issues.append(
                    {
                        "code": "INVALID_LEDGER_NAME",
                        "severity": "error",
                        "message": (
                            f"Ledger '{r.final_ledger}' not found in Tally Chart of Accounts."
                        ),
                    }
                )
        else:
            unmapped_count += 1
            sugg_suffix = f" (suggested: {r.suggested_ledger})" if r.suggested_ledger else ""
            if r.source_ledger_name and r.source_ledger_name.strip():
                issues.append(
                    {
                        "code": "INVALID_LEDGER_NAME",
                        "severity": "error",
                        "message": (
                            f"Source ledger '{r.source_ledger_name}' does not match "
                            f"Tally Chart of Accounts{sugg_suffix}."
                        ),
                    }
                )
            else:
                issues.append(
                    {
                        "code": "UNMAPPED_LEDGER",
                        "severity": "error",
                        "message": f"Ledger is unmapped{sugg_suffix}.",
                    }
                )

        if batch.grouping_mode == "per_row_with_offset" or has_offset:
            eff_offset = (r.offset_ledger or batch.default_offset_ledger or "").strip()
            if not eff_offset or eff_offset.lower() not in ledger_set:
                issues.append(
                    {
                        "code": "MISSING_OFFSET_LEDGER",
                        "severity": "error",
                        "message": "Cash/Bank offset ledger is missing or not in Tally CoA.",
                    }
                )

        r.validation_issues = issues
        has_error = any(iss.get("severity") == "error" for iss in issues)
        r.is_valid = not has_error and bool(r.final_ledger)
        if r.is_valid:
            valid_count += 1
        if has_error:
            error_count += 1

        dr = round_money(r.debit_amount)
        cr = round_money(r.credit_amount)
        if batch.grouping_mode == "per_row_with_offset" or (
            has_offset and ((dr > 0 and cr == 0) or (cr > 0 and dr == 0))
        ):
            amt = dr if dr > 0 else cr
            debit_total += amt
            credit_total += amt
        else:
            debit_total += dr
            credit_total += cr

        grp_key = (
            (r.reference or f"ROW-{r.row_number}")
            if batch.grouping_mode == "by_reference"
            else "SINGLE"
        )
        grp = group_totals.setdefault(
            grp_key, {"debit": Decimal("0.0000"), "credit": Decimal("0.0000")}
        )
        if batch.grouping_mode == "per_row_with_offset":
            amt = dr if dr > 0 else cr
            grp["debit"] += amt
            grp["credit"] += amt
        else:
            grp["debit"] += dr
            grp["credit"] += cr

    debit_total = round_money(debit_total)
    credit_total = round_money(credit_total)

    unbalanced_groups: list[dict[str, Any]] = []
    for gkey, sums in group_totals.items():
        d_s = round_money(sums["debit"])
        c_s = round_money(sums["credit"])
        if d_s != c_s or d_s <= Decimal("0.00"):
            unbalanced_groups.append(
                {
                    "group": gkey,
                    "debit_total": f"{d_s:.2f}",
                    "credit_total": f"{c_s:.2f}",
                    "variance": f"{round_money(d_s - c_s):.2f}",
                }
            )

    is_balanced = (
        len(unbalanced_groups) == 0
        and debit_total == credit_total
        and debit_total > Decimal("0.00")
    )
    batch.debit_total = debit_total
    batch.credit_total = credit_total
    batch.total_rows = len(rows)
    batch.valid_rows = valid_count
    batch.unmapped_rows = unmapped_count
    batch.error_rows = error_count
    batch.duplicate_rows = dup_count
    batch.is_balanced = is_balanced

    batch.validation_report = {
        "total_rows": len(rows),
        "active_rows": sum(1 for r in rows if not r.is_excluded),
        "valid_rows": valid_count,
        "unmapped_rows": unmapped_count,
        "error_rows": error_count,
        "duplicate_rows": dup_count,
        "debit_total": f"{debit_total:.2f}",
        "credit_total": f"{credit_total:.2f}",
        "variance": f"{round_money(debit_total - credit_total):.2f}",
        "is_balanced": is_balanced,
        "unbalanced_groups": unbalanced_groups,
        "ready_for_draft": (
            is_balanced
            and error_count == 0
            and unmapped_count == 0
            and batch.tally_connection_id is not None
        ),
        "coa_ledger_count": len(ledgers),
    }


def _populate_batch_rows(
    db: Session,
    *,
    batch: JournalImportBatch,
    table: ParsedTable,
    ledgers: list[TallyMasterRecord],
    llm_suggester: JournalLLMSuggester | None = None,
) -> None:
    db.execute(
        delete(JournalImportRow).where(
            JournalImportRow.batch_id == batch.id,
            JournalImportRow.organization_id == batch.organization_id,
        )
    )
    db.flush()

    header_idx = batch.header_row_index
    cols = batch.detected_columns
    cmap = batch.column_mapping
    org_rules = list(
        db.scalars(
            select(JournalMappingRule)
            .where(
                JournalMappingRule.organization_id == batch.organization_id,
                JournalMappingRule.is_active.is_(True),
            )
            .order_by(JournalMappingRule.priority.asc(), JournalMappingRule.created_at.asc())
        ).all()
    )

    seen_signatures: dict[tuple[Any, ...], int] = {}
    llm_budget = [50]
    data_rows = table.raw_rows[header_idx + 1 :]

    for offset, cells in enumerate(data_rows):
        excel_row_num = header_idx + 2 + offset
        row_dict: dict[str, Any] = {
            col: (cells[idx] if idx < len(cells) else "") for idx, col in enumerate(cols)
        }
        if not any(str(v).strip() != "" for v in row_dict.values()):
            continue

        issues: list[dict[str, Any]] = []
        raw_date = row_dict.get(cmap["date"]) if cmap.get("date") else None
        parsed_date, date_err = _parse_date_cell(raw_date)
        if date_err:
            issues.append(
                {
                    "code": date_err,
                    "severity": "error",
                    "message": (
                        "Transaction date is missing."
                        if date_err == "MISSING_DATE"
                        else f"Invalid date value '{raw_date}'."
                    ),
                }
            )

        raw_ref = (
            str(row_dict.get(cmap["reference"]) or "").strip() if cmap.get("reference") else ""
        )
        desc = (
            str(row_dict.get(cmap["description"]) or "").strip() if cmap.get("description") else ""
        )
        if not desc:
            issues.append(
                {
                    "code": "MISSING_DESCRIPTION",
                    "severity": "warning",
                    "message": "Transaction description/narration is empty.",
                }
            )

        source_ledger = (
            str(row_dict.get(cmap["ledger"]) or "").strip() if cmap.get("ledger") else ""
        )
        row_offset = (
            str(row_dict.get(cmap["offset_ledger"]) or "").strip()
            if cmap.get("offset_ledger")
            else ""
        )

        # Parse amounts (Debit/Credit columns OR Amount + Dr/Cr column)
        debit_amt = Decimal("0.0000")
        credit_amt = Decimal("0.0000")
        dr_cr_flag: str | None = None
        amount_error = False

        if cmap.get("debit") or cmap.get("credit"):
            d_raw = row_dict.get(cmap["debit"]) if cmap.get("debit") else None
            c_raw = row_dict.get(cmap["credit"]) if cmap.get("credit") else None
            d_parsed, d_err = _parse_decimal_cell(d_raw)
            c_parsed, c_err = _parse_decimal_cell(c_raw)
            if d_err or c_err:
                amount_error = True
                issues.append(
                    {
                        "code": "INVALID_AMOUNT",
                        "severity": "error",
                        "message": f"Invalid numeric amount (debit='{d_raw}', credit='{c_raw}').",
                    }
                )
            else:
                debit_amt = d_parsed or Decimal("0.0000")
                credit_amt = c_parsed or Decimal("0.0000")
        elif cmap.get("amount"):
            a_raw = row_dict.get(cmap["amount"])
            a_parsed, a_err = _parse_decimal_cell(a_raw)
            if a_err or a_parsed is None:
                amount_error = True
                issues.append(
                    {
                        "code": "INVALID_AMOUNT",
                        "severity": "error",
                        "message": f"Invalid amount '{a_raw}'.",
                    }
                )
            else:
                side_raw = (
                    str(row_dict.get(cmap["dr_cr"]) or "").strip().lower()
                    if cmap.get("dr_cr")
                    else ""
                )
                if side_raw in ("cr", "credit", "c"):
                    credit_amt = a_parsed
                    dr_cr_flag = "credit"
                elif side_raw in ("dr", "debit", "d"):
                    debit_amt = a_parsed
                    dr_cr_flag = "debit"
                elif a_parsed < Decimal("0"):
                    credit_amt = abs(a_parsed)
                    dr_cr_flag = "credit"
                else:
                    debit_amt = a_parsed
                    dr_cr_flag = "debit"

        if not amount_error:
            if debit_amt < Decimal("0") or credit_amt < Decimal("0"):
                issues.append(
                    {
                        "code": "NEGATIVE_AMOUNT",
                        "severity": "error",
                        "message": "Debit and credit amounts cannot be negative.",
                    }
                )
            elif debit_amt > Decimal("0") and credit_amt > Decimal("0"):
                issues.append(
                    {
                        "code": "BOTH_DEBIT_AND_CREDIT",
                        "severity": "error",
                        "message": "A single row cannot carry both positive debit and credit.",
                    }
                )
            elif debit_amt == Decimal("0") and credit_amt == Decimal("0"):
                issues.append(
                    {
                        "code": "MISSING_AMOUNT",
                        "severity": "error",
                        "message": "Row amount is missing or zero.",
                    }
                )
            elif dr_cr_flag is None:
                dr_cr_flag = "debit" if debit_amt > Decimal("0") else "credit"

        # Duplicate row detection inside batch
        sig = (
            parsed_date.isoformat() if parsed_date else "",
            raw_ref.lower(),
            desc.lower(),
            source_ledger.lower(),
            f"{debit_amt:.2f}",
            f"{credit_amt:.2f}",
        )
        is_dup = False
        dup_of: int | None = None
        if sig in seen_signatures:
            is_dup = True
            dup_of = seen_signatures[sig]
            issues.append(
                {
                    "code": "DUPLICATE_ROW",
                    "severity": "error",
                    "message": (
                        f"Duplicate of Excel row #{dup_of}. Exclude or modify before posting."
                    ),
                }
            )
        else:
            seen_signatures[sig] = excel_row_num

        amt_str = f"{(debit_amt if debit_amt > 0 else credit_amt):.2f}"
        match_info = _match_row_ledger(
            source_ledger=source_ledger or None,
            description=desc or None,
            amount_str=amt_str,
            side=dr_cr_flag or "debit",
            ledgers=ledgers,
            org_rules=org_rules,
            use_llm_suggestions=batch.use_llm_suggestions,
            llm_suggester=llm_suggester,
            llm_call_budget=llm_budget,
        )

        db.add(
            JournalImportRow(
                organization_id=batch.organization_id,
                batch_id=batch.id,
                row_number=excel_row_num,
                entry_date=parsed_date,
                reference=raw_ref or None,
                description=desc or None,
                raw_row=row_dict,
                source_ledger_name=source_ledger or None,
                dr_cr=dr_cr_flag,
                debit_amount=debit_amt,
                credit_amount=credit_amt,
                suggested_ledger=match_info["suggested_ledger"],
                suggestion_confidence=match_info["suggestion_confidence"],
                suggestion_source=match_info["suggestion_source"],
                llm_suggestion=match_info["llm_suggestion"],
                final_ledger=match_info["final_ledger"],
                mapping_status=match_info["mapping_status"],
                offset_ledger=row_offset or None,
                is_duplicate=is_dup,
                duplicate_of_row=dup_of,
                is_excluded=False,
                validation_issues=issues,
                is_valid=False,
            )
        )

    db.flush()
    _recompute_batch_validation_and_totals(db, batch=batch, ledgers=ledgers)


def _get_batch_for_org(
    db: Session,
    *,
    organization_id: uuid.UUID,
    batch_id: uuid.UUID,
) -> JournalImportBatch:
    batch = db.scalar(
        select(JournalImportBatch).where(
            JournalImportBatch.id == batch_id,
            JournalImportBatch.organization_id == organization_id,
        )
    )
    if batch is None:
        raise NotFoundError("Journal import batch not found in this organization.")
    return batch


def _get_tally_ledgers(
    db: Session,
    *,
    organization_id: uuid.UUID,
    conn: TallyConnection | None,
) -> list[TallyMasterRecord]:
    if conn is None:
        return []
    return list(
        db.scalars(
            select(TallyMasterRecord)
            .where(
                TallyMasterRecord.organization_id == organization_id,
                TallyMasterRecord.connection_id == conn.id,
                TallyMasterRecord.master_type == "ledger",
            )
            .order_by(TallyMasterRecord.name.asc())
        ).all()
    )


def fetch_chart_of_accounts(
    db: Session,
    *,
    ctx: TenantContext,
    connection_id: uuid.UUID | None = None,
    refresh_from_tally: bool = False,
) -> TallyChartOfAccountsResponse:
    conn = _resolve_tally_connection(
        db, organization_id=ctx.organization_id, requested_conn_id=connection_id
    )
    if conn is None:
        return TallyChartOfAccountsResponse(
            connection_id=None,
            connection_name=None,
            tally_company_name=None,
            ledgers=[],
            groups=[],
            sync_job_id=None,
        )

    sync_job_id: uuid.UUID | None = None
    if refresh_from_tally:
        job = tally_service.queue_read_job(
            db,
            ctx=ctx,
            payload=TallyReadJobRequest(
                connection_id=conn.id,
                operation=TallyCommandType.FETCH_CHART_OF_ACCOUNTS,
            ),
        )
        sync_job_id = job.id

    masters = list(
        db.scalars(
            select(TallyMasterRecord)
            .where(
                TallyMasterRecord.organization_id == ctx.organization_id,
                TallyMasterRecord.connection_id == conn.id,
            )
            .order_by(TallyMasterRecord.name.asc())
        ).all()
    )
    return TallyChartOfAccountsResponse(
        connection_id=conn.id,
        connection_name=conn.name,
        tally_company_name=conn.tally_company_name,
        ledgers=[
            {
                "name": m.name,
                "parent_name": m.parent_name,
                "gstin": m.gstin,
                "opening_balance": f"{m.opening_balance:.2f}",
            }
            for m in masters
            if m.master_type == "ledger"
        ],
        groups=[
            {"name": m.name, "parent_name": m.parent_name, "is_revenue": m.is_revenue}
            for m in masters
            if m.master_type == "group"
        ],
        sync_job_id=sync_job_id,
    )


def create_mapping_rule(
    db: Session,
    *,
    ctx: TenantContext,
    payload: JournalMappingRuleCreate,
) -> JournalMappingRule:
    rule = JournalMappingRule(
        organization_id=ctx.organization_id,
        rule_name=payload.rule_name.strip(),
        match_field=payload.match_field,
        pattern=payload.pattern.strip(),
        is_regex=payload.is_regex,
        target_ledger_name=payload.target_ledger_name.strip(),
        priority=payload.priority,
        is_active=True,
    )
    db.add(rule)
    db.flush()
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="journal.mapping_rule_created",
        resource_type="journal_mapping_rule",
        resource_id=rule.id,
        after_state={"pattern": rule.pattern, "target": rule.target_ledger_name},
    )
    db.commit()
    db.refresh(rule)
    return rule


def list_mapping_rules(db: Session, *, ctx: TenantContext) -> list[JournalMappingRule]:
    return list(
        db.scalars(
            select(JournalMappingRule)
            .where(JournalMappingRule.organization_id == ctx.organization_id)
            .order_by(JournalMappingRule.priority.asc(), JournalMappingRule.created_at.desc())
        ).all()
    )


def upload_journal_spreadsheet(
    db: Session,
    *,
    ctx: TenantContext,
    filename: str,
    content_type: str,
    file_bytes: bytes,
    tally_connection_id: uuid.UUID | None = None,
    company_id: uuid.UUID | None = None,
    sheet_name: str | None = None,
    header_row_index: int | None = None,
    grouping_mode: str = "single_voucher",
    default_offset_ledger: str | None = None,
    use_llm_suggestions: bool = False,
    column_mapping_json: str | None = None,
    llm_suggester: JournalLLMSuggester | None = None,
) -> JournalImportBatch:
    if not file_bytes:
        raise AppError("Uploaded spreadsheet is empty.", code="EMPTY_FILE", status_code=400)

    validated_company_id = verify_company_in_org(
        db, organization_id=ctx.organization_id, company_id=company_id
    )
    conn = _resolve_tally_connection(
        db, organization_id=ctx.organization_id, requested_conn_id=tally_connection_id
    )
    ledgers = _get_tally_ledgers(db, organization_id=ctx.organization_id, conn=conn)
    table = _load_tabular_sheet(
        filename=filename, file_bytes=file_bytes, requested_sheet=sheet_name
    )
    detected_idx, cols = _detect_header_row(table.raw_rows, override_index=header_row_index)

    override_map: dict[str, Any] | None = None
    if column_mapping_json:
        try:
            override_map = dict(json.loads(column_mapping_json))
        except Exception as exc:
            raise AppError(f"Invalid column_mapping JSON: {exc}", status_code=422) from exc
    cmap = _infer_column_mapping(cols, override=override_map)

    sha = hashlib.sha256(file_bytes).hexdigest()
    preview_rows = table.raw_rows[:12]

    batch = JournalImportBatch(
        organization_id=ctx.organization_id,
        company_id=validated_company_id or (conn.company_id if conn else None),
        tally_connection_id=conn.id if conn else None,
        created_by_user_id=ctx.user_id,
        filename=filename,
        content_type=content_type or "application/octet-stream",
        file_size_bytes=len(file_bytes),
        file_sha256=sha,
        raw_file_base64=base64.b64encode(file_bytes).decode("ascii"),
        available_sheets=table.available_sheets,
        selected_sheet=table.selected_sheet,
        header_row_index=detected_idx,
        detected_columns=cols,
        column_mapping=cmap,
        raw_preview_rows=preview_rows,
        grouping_mode=grouping_mode,
        default_offset_ledger=default_offset_ledger.strip() if default_offset_ledger else None,
        use_llm_suggestions=use_llm_suggestions,
        status=JournalBatchStatus.UPLOADED,
    )
    db.add(batch)
    db.flush()

    _populate_batch_rows(
        db,
        batch=batch,
        table=table,
        ledgers=ledgers,
        llm_suggester=llm_suggester,
    )
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="journal.spreadsheet_uploaded",
        resource_type="journal_import_batch",
        resource_id=batch.id,
        after_state={
            "filename": batch.filename,
            "sheet": batch.selected_sheet,
            "total_rows": batch.total_rows,
            "is_balanced": batch.is_balanced,
        },
    )
    db.commit()
    db.refresh(batch)
    return batch


def reconfigure_batch(
    db: Session,
    *,
    ctx: TenantContext,
    batch_id: uuid.UUID,
    payload: JournalBatchConfigureRequest,
    llm_suggester: JournalLLMSuggester | None = None,
) -> JournalImportBatch:
    batch = _get_batch_for_org(db, organization_id=ctx.organization_id, batch_id=batch_id)
    if batch.status not in (JournalBatchStatus.UPLOADED, JournalBatchStatus.MAPPED):
        raise AppError(
            "Batch configuration cannot be changed after voucher drafts are generated.",
            status_code=409,
        )

    conn = _resolve_tally_connection(
        db,
        organization_id=ctx.organization_id,
        requested_conn_id=payload.tally_connection_id or batch.tally_connection_id,
    )
    batch.tally_connection_id = conn.id if conn else None
    if payload.grouping_mode is not None:
        batch.grouping_mode = payload.grouping_mode
    if payload.default_offset_ledger is not None:
        batch.default_offset_ledger = payload.default_offset_ledger.strip() or None
    if payload.use_llm_suggestions is not None:
        batch.use_llm_suggestions = payload.use_llm_suggestions

    file_bytes = base64.b64decode(batch.raw_file_base64)
    table = _load_tabular_sheet(
        filename=batch.filename,
        file_bytes=file_bytes,
        requested_sheet=payload.selected_sheet or batch.selected_sheet,
    )
    detected_idx, cols = _detect_header_row(
        table.raw_rows,
        override_index=(
            payload.header_row_index
            if payload.header_row_index is not None
            else (
                None
                if payload.selected_sheet and payload.selected_sheet != batch.selected_sheet
                else batch.header_row_index
            )
        ),
    )
    batch.selected_sheet = table.selected_sheet
    batch.header_row_index = detected_idx
    batch.detected_columns = cols
    batch.column_mapping = _infer_column_mapping(cols, override=payload.column_mapping)
    batch.raw_preview_rows = table.raw_rows[:12]

    ledgers = _get_tally_ledgers(db, organization_id=ctx.organization_id, conn=conn)
    _populate_batch_rows(
        db,
        batch=batch,
        table=table,
        ledgers=ledgers,
        llm_suggester=llm_suggester,
    )
    db.commit()
    db.refresh(batch)
    return batch


def update_row_mappings(
    db: Session,
    *,
    ctx: TenantContext,
    batch_id: uuid.UUID,
    payload: JournalRowMappingsUpdateRequest,
) -> JournalImportBatch:
    batch = _get_batch_for_org(db, organization_id=ctx.organization_id, batch_id=batch_id)
    if batch.status not in (JournalBatchStatus.UPLOADED, JournalBatchStatus.MAPPED):
        raise AppError("Row mappings can only be edited before draft generation.", status_code=409)

    conn = _resolve_tally_connection(
        db, organization_id=ctx.organization_id, requested_conn_id=batch.tally_connection_id
    )
    ledgers = _get_tally_ledgers(db, organization_id=ctx.organization_id, conn=conn)
    ledgers_by_lower = {m.name.strip().lower(): m.name for m in ledgers}

    for item in payload.mappings:
        row = db.scalar(
            select(JournalImportRow).where(
                JournalImportRow.id == item.row_id,
                JournalImportRow.batch_id == batch.id,
                JournalImportRow.organization_id == ctx.organization_id,
            )
        )
        if row is None:
            raise NotFoundError(f"Journal row {item.row_id} not found in batch.")

        if item.is_excluded is not None:
            row.is_excluded = item.is_excluded
        if item.offset_ledger is not None:
            cleaned_off = item.offset_ledger.strip()
            if cleaned_off and cleaned_off.lower() not in ledgers_by_lower:
                raise AppError(
                    f"Offset ledger '{cleaned_off}' not found in Tally Chart of Accounts.",
                    code="UNKNOWN_TALLY_LEDGER",
                    status_code=422,
                )
            row.offset_ledger = ledgers_by_lower.get(cleaned_off.lower()) if cleaned_off else None
        if item.final_ledger is not None:
            cleaned = item.final_ledger.strip()
            if cleaned == "":
                row.final_ledger = None
                row.mapping_status = "unmapped"
            else:
                exact = ledgers_by_lower.get(cleaned.lower())
                if exact is None:
                    raise AppError(
                        f"Ledger '{cleaned}' not found in Tally Chart of Accounts.",
                        code="UNKNOWN_TALLY_LEDGER",
                        status_code=422,
                    )
                row.final_ledger = exact
                row.mapping_status = "manual"
                row.suggestion_source = "manual"

    _recompute_batch_validation_and_totals(db, batch=batch, ledgers=ledgers)
    if batch.unmapped_rows == 0 and batch.error_rows == 0 and batch.is_balanced:
        batch.status = JournalBatchStatus.MAPPED
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="journal.rows_mapped",
        resource_type="journal_import_batch",
        resource_id=batch.id,
        after_state={"unmapped_rows": batch.unmapped_rows, "is_balanced": batch.is_balanced},
    )
    db.commit()
    db.refresh(batch)
    return batch


def _infer_journal_ledger_parent(
    name: str, *, is_offset: bool = False, has_debit: bool = True
) -> str:
    low = name.strip().lower()
    if "cash" in low:
        return "Cash-in-Hand"
    if is_offset or any(
        tok in low for tok in ("bank", "hdfc", "icici", "sbi", "axis", "kotak", "yes bank")
    ):
        return "Bank Accounts"
    if any(tok in low for tok in ("income", "revenue", "sales", "interest received", "commission")):
        return "Indirect Incomes"
    if has_debit or any(
        tok in low
        for tok in (
            "expense",
            "rent",
            "electric",
            "power",
            "travel",
            "conveyance",
            "internet",
            "salary",
            "printing",
            "stationery",
            "freight",
            "charge",
            "fee",
            "repair",
            "office",
            "maintenance",
        )
    ):
        return "Indirect Expenses"
    return "Indirect Incomes"


def create_missing_journal_ledgers(
    db: Session,
    *,
    ctx: TenantContext,
    batch_id: uuid.UUID,
    row_id: uuid.UUID | None = None,
) -> JournalImportBatch:
    """Queue creation of unmapped/missing source and offset ledgers for a journal batch or row."""
    batch = _get_batch_for_org(db, organization_id=ctx.organization_id, batch_id=batch_id)
    conn = _resolve_tally_connection(
        db, organization_id=ctx.organization_id, requested_conn_id=batch.tally_connection_id
    )
    if conn is None:
        raise NotFoundError("No active Tally connection found for organization.")

    ledgers = _get_tally_ledgers(db, organization_id=ctx.organization_id, conn=conn)
    existing_lower = {m.name.strip().lower() for m in ledgers}
    row_query = select(JournalImportRow).where(
        JournalImportRow.batch_id == batch.id,
        JournalImportRow.organization_id == ctx.organization_id,
    )
    if row_id is not None:
        row_query = row_query.where(JournalImportRow.id == row_id)
    rows = list(db.scalars(row_query).all())
    if row_id is not None and not rows:
        raise NotFoundError("Journal import row not found in this batch.")

    missing_specs: list[dict[str, Any]] = []
    seen_lower: set[str] = set()

    def _add_if_missing(raw_name: str | None, *, is_offset: bool, has_debit: bool) -> None:
        clean = (raw_name or "").strip()
        if not clean:
            return
        low = clean.lower()
        if low in existing_lower or low in seen_lower:
            return
        seen_lower.add(low)
        missing_specs.append(
            {
                "name": clean,
                "parent_name": _infer_journal_ledger_parent(
                    clean, is_offset=is_offset, has_debit=has_debit
                ),
            }
        )

    if row_id is None and batch.default_offset_ledger:
        _add_if_missing(batch.default_offset_ledger, is_offset=True, has_debit=False)

    for r in rows:
        if r.is_excluded:
            continue
        if not r.final_ledger and r.source_ledger_name:
            _add_if_missing(
                r.source_ledger_name,
                is_offset=False,
                has_debit=Decimal(str(r.debit_amount or 0)) >= Decimal(str(r.credit_amount or 0)),
            )
        if r.offset_ledger:
            _add_if_missing(r.offset_ledger, is_offset=True, has_debit=False)

    if not missing_specs:
        return re_evaluate_journal_batch_after_master_sync(
            db, organization_id=ctx.organization_id, batch_id=batch.id
        )

    job = tally_service.queue_ledger_creation_job(
        db,
        ctx=ctx,
        connection_id=conn.id,
        ledgers=missing_specs,
        journal_batch_id=batch.id,
    )
    report = dict(batch.validation_report or {})
    report["ledger_creation_status"] = "creating_ledgers"
    report["ledger_creation_job_id"] = str(job.id)
    report.pop("ledger_creation_error", None)
    batch.validation_report = report
    batch.tally_connection_id = conn.id
    db.commit()
    db.refresh(batch)
    return batch


def re_evaluate_journal_batch_after_master_sync(
    db: Session,
    *,
    organization_id: uuid.UUID,
    batch_id: uuid.UUID,
) -> JournalImportBatch:
    """Re-match journal rows against synced Tally masters after master creation."""
    batch = _get_batch_for_org(db, organization_id=organization_id, batch_id=batch_id)
    conn = _resolve_tally_connection(
        db, organization_id=organization_id, requested_conn_id=batch.tally_connection_id
    )
    ledgers = _get_tally_ledgers(db, organization_id=organization_id, conn=conn)
    ledgers_by_lower = {m.name.strip().lower(): m.name for m in ledgers}

    if batch.default_offset_ledger:
        exact_def = ledgers_by_lower.get(batch.default_offset_ledger.strip().lower())
        if exact_def:
            batch.default_offset_ledger = exact_def

    rows = list(
        db.scalars(
            select(JournalImportRow).where(
                JournalImportRow.batch_id == batch.id,
                JournalImportRow.organization_id == organization_id,
            )
        ).all()
    )
    for r in rows:
        if r.is_excluded:
            continue
        if not r.final_ledger and r.source_ledger_name:
            exact = ledgers_by_lower.get(r.source_ledger_name.strip().lower())
            if exact:
                r.final_ledger = exact
                r.mapping_status = "exact"
                r.suggestion_source = "exact"
        if r.offset_ledger:
            exact_off = ledgers_by_lower.get(r.offset_ledger.strip().lower())
            if exact_off:
                r.offset_ledger = exact_off

    _recompute_batch_validation_and_totals(db, batch=batch, ledgers=ledgers)
    if batch.unmapped_rows == 0 and batch.error_rows == 0 and batch.is_balanced:
        batch.status = JournalBatchStatus.MAPPED
    report = dict(batch.validation_report or {})
    report["ledger_creation_status"] = "ready"
    report.pop("ledger_creation_error", None)
    batch.validation_report = report
    db.commit()
    db.refresh(batch)
    return batch


def sync_pending_ledger_job(db: Session, *, batch: JournalImportBatch) -> JournalImportBatch:
    """Reconcile a batch stuck in creating_ledgers if its queued TallySyncJob already finished."""
    report = dict(batch.validation_report or {})
    if report.get("ledger_creation_status") != "creating_ledgers":
        return batch
    job_id_str = report.get("ledger_creation_job_id")
    if not job_id_str:
        return batch
    try:
        job_uuid = uuid.UUID(str(job_id_str))
    except ValueError:
        return batch
    job = db.scalar(select(TallySyncJob).where(TallySyncJob.id == job_uuid))
    if job is None:
        return batch
    if job.status == TallyJobStatus.SUCCEEDED:
        return re_evaluate_journal_batch_after_master_sync(
            db, organization_id=batch.organization_id, batch_id=batch.id
        )
    if job.status in (TallyJobStatus.FAILED, TallyJobStatus.DEAD_LETTER):
        report["ledger_creation_status"] = "ledger_creation_failed"
        report["ledger_creation_error"] = job.error_message
        batch.validation_report = report
        db.commit()
        db.refresh(batch)
    return batch


def accept_suggested_mappings(
    db: Session,
    *,
    ctx: TenantContext,
    batch_id: uuid.UUID,
) -> JournalImportBatch:
    """Human confirmation action promoting suggested_ledger -> final_ledger for unmapped rows."""
    batch = _get_batch_for_org(db, organization_id=ctx.organization_id, batch_id=batch_id)
    conn = _resolve_tally_connection(
        db, organization_id=ctx.organization_id, requested_conn_id=batch.tally_connection_id
    )
    ledgers = _get_tally_ledgers(db, organization_id=ctx.organization_id, conn=conn)
    ledgers_by_lower = {m.name.strip().lower(): m.name for m in ledgers}

    rows = list(
        db.scalars(
            select(JournalImportRow).where(
                JournalImportRow.batch_id == batch.id,
                JournalImportRow.organization_id == ctx.organization_id,
            )
        ).all()
    )
    for row in rows:
        if not row.is_excluded and row.final_ledger is None and row.suggested_ledger:
            exact = ledgers_by_lower.get(row.suggested_ledger.strip().lower())
            if exact:
                row.final_ledger = exact
                row.mapping_status = "manual"

    _recompute_batch_validation_and_totals(db, batch=batch, ledgers=ledgers)
    if batch.unmapped_rows == 0 and batch.error_rows == 0 and batch.is_balanced:
        batch.status = JournalBatchStatus.MAPPED
    db.commit()
    db.refresh(batch)
    return batch


def exclude_duplicate_rows(
    db: Session,
    *,
    ctx: TenantContext,
    batch_id: uuid.UUID,
) -> JournalImportBatch:
    batch = _get_batch_for_org(db, organization_id=ctx.organization_id, batch_id=batch_id)
    conn = _resolve_tally_connection(
        db, organization_id=ctx.organization_id, requested_conn_id=batch.tally_connection_id
    )
    ledgers = _get_tally_ledgers(db, organization_id=ctx.organization_id, conn=conn)
    rows = list(
        db.scalars(
            select(JournalImportRow).where(
                JournalImportRow.batch_id == batch.id,
                JournalImportRow.organization_id == ctx.organization_id,
            )
        ).all()
    )
    for row in rows:
        if row.is_duplicate:
            row.is_excluded = True
    _recompute_batch_validation_and_totals(db, batch=batch, ledgers=ledgers)
    db.commit()
    db.refresh(batch)
    return batch


def _ensure_journal_workflow_definition(db: Session, *, ctx: TenantContext) -> WorkflowDefinition:
    existing = db.scalar(
        select(WorkflowDefinition).where(
            WorkflowDefinition.organization_id == ctx.organization_id,
            WorkflowDefinition.code == "journal-entry-approval",
        )
    )
    if existing is not None:
        return existing

    return wf_service.create_workflow_definition(
        db,
        ctx=ctx,
        payload=WorkflowDefinitionCreate(
            name="Excel Journal Entry Approval",
            code="journal-entry-approval",
            resource_type="tally_voucher",
            require_reviewer=True,
            require_checker=True,
            allow_self_approval=False,
            amount_threshold_for_checker=Decimal("0.00"),
            tasks_template=[
                TaskTemplateItem(
                    task_key="validate_policy",
                    task_name="Verify Reviewer & Checker Approvals",
                    task_type="validate_policy",
                    sequence_order=1,
                    max_retries=0,
                    timeout_seconds=15,
                ),
                TaskTemplateItem(
                    task_key="tally_post",
                    task_name="Queue Approved Journal Voucher to Tally",
                    task_type="tally_post",
                    sequence_order=2,
                    max_retries=1,
                    timeout_seconds=30,
                ),
            ],
        ),
    )


def generate_journal_drafts(
    db: Session,
    *,
    ctx: TenantContext,
    batch_id: uuid.UUID,
    payload: JournalGenerateDraftsRequest,
) -> JournalImportBatch:
    batch = _get_batch_for_org(db, organization_id=ctx.organization_id, batch_id=batch_id)
    if batch.status in (
        JournalBatchStatus.DRAFT_GENERATED,
        JournalBatchStatus.PENDING_REVIEWER,
        JournalBatchStatus.PENDING_CHECKER,
        JournalBatchStatus.APPROVED,
        JournalBatchStatus.POSTED,
    ):
        raise ConflictError("Journal voucher drafts have already been generated for this batch.")

    conn = _resolve_tally_connection(
        db, organization_id=ctx.organization_id, requested_conn_id=batch.tally_connection_id
    )
    if conn is None:
        raise NotFoundError("No active Tally connection found for organization.")

    ledgers = _get_tally_ledgers(db, organization_id=ctx.organization_id, conn=conn)
    _recompute_batch_validation_and_totals(db, batch=batch, ledgers=ledgers)

    if not batch.is_balanced:
        raise AppError(
            message=(
                f"Journal is unbalanced: debits ({batch.debit_total:.2f}) != "
                f"credits ({batch.credit_total:.2f})."
            ),
            code="UNBALANCED_JOURNAL",
            status_code=422,
            details=batch.validation_report,
        )
    if batch.unmapped_rows > 0 or batch.error_rows > 0:
        raise AppError(
            message=(
                f"Cannot generate drafts: {batch.unmapped_rows} unmapped row(s) and "
                f"{batch.error_rows} error row(s) remain."
            ),
            code="JOURNAL_VALIDATION_FAILED",
            status_code=422,
            details=batch.validation_report,
        )

    active_rows = list(
        db.scalars(
            select(JournalImportRow)
            .where(
                JournalImportRow.batch_id == batch.id,
                JournalImportRow.organization_id == ctx.organization_id,
                JournalImportRow.is_excluded.is_(False),
            )
            .order_by(JournalImportRow.row_number.asc())
        ).all()
    )
    if not active_rows:
        raise AppError("No active rows available to generate journal vouchers.", status_code=422)

    groups: dict[str, list[JournalImportRow]] = {}
    for row in active_rows:
        if batch.grouping_mode == "by_reference":
            key = row.reference or f"JRN-{row.row_number}"
        elif batch.grouping_mode == "per_row_with_offset":
            key = row.reference or f"JRN-ROW-{row.row_number}"
        else:
            key = "BATCH-JOURNAL"
        groups.setdefault(key, []).append(row)

    defn = _ensure_journal_workflow_definition(db, ctx=ctx)
    batch_tag = str(batch.id)[:6].upper()

    for idx, (gkey, g_rows) in enumerate(groups.items(), start=1):
        entries: list[TallyVoucherEntryInput] = []
        g_debit = Decimal("0.0000")
        g_credit = Decimal("0.0000")
        for r in g_rows:
            assert r.final_ledger is not None
            dr = round_money(r.debit_amount)
            cr = round_money(r.credit_amount)
            eff_offset = r.offset_ledger or batch.default_offset_ledger
            if batch.grouping_mode == "per_row_with_offset" or (
                eff_offset and ((dr > 0 and cr == 0) or (cr > 0 and dr == 0))
            ):
                assert eff_offset is not None
                amt = dr if dr > 0 else cr
                primary_is_debit = dr > 0
                entries.append(
                    TallyVoucherEntryInput(
                        ledger_name=r.final_ledger, amount=amt, is_debit=primary_is_debit
                    )
                )
                entries.append(
                    TallyVoucherEntryInput(
                        ledger_name=eff_offset, amount=amt, is_debit=not primary_is_debit
                    )
                )
                g_debit += amt
                g_credit += amt
            else:
                if dr > 0:
                    entries.append(
                        TallyVoucherEntryInput(ledger_name=r.final_ledger, amount=dr, is_debit=True)
                    )
                    g_debit += dr
                elif cr > 0:
                    entries.append(
                        TallyVoucherEntryInput(
                            ledger_name=r.final_ledger, amount=cr, is_debit=False
                        )
                    )
                    g_credit += cr

        g_debit = round_money(g_debit)
        g_credit = round_money(g_credit)
        if g_debit != g_credit or g_debit <= Decimal("0"):
            raise AppError(
                message=f"Voucher group '{gkey}' is unbalanced ({g_debit:.2f} vs {g_credit:.2f}).",
                code="UNBALANCED_JOURNAL",
                status_code=422,
            )

        ext_ref = f"JRN-{batch_tag}-{gkey}"[:120]
        if idx > 1 and gkey == "BATCH-JOURNAL":
            ext_ref = f"JRN-{batch_tag}-{idx}"
        v_date = payload.voucher_date_override or g_rows[0].entry_date or date.today()
        descriptions = [r.description for r in g_rows if r.description]
        narration_body = "; ".join(descriptions[:3]) or f"Excel journal batch {batch.filename}"
        if payload.narration_prefix:
            narration_body = f"{payload.narration_prefix}: {narration_body}"

        voucher = tally_service.create_draft_voucher(
            db,
            ctx=ctx,
            payload=TallyVoucherDraftCreate(
                connection_id=conn.id,
                company_id=conn.company_id,
                voucher_type=TallyVoucherType.JOURNAL,
                external_reference=ext_ref,
                voucher_date=v_date,
                narration=narration_body[:950],
                total_amount=g_debit,
                gst_applicable=False,
                entries=entries,
                request_approval=False,
            ),
        )
        wf = wf_service.create_workflow_instance(
            db,
            ctx=ctx,
            payload=WorkflowInstanceCreate(
                definition_id=defn.id,
                company_id=conn.company_id,
                resource_type="tally_voucher",
                resource_id=voucher.id,
                title=f"Journal ({ext_ref}): {batch.filename}",
                amount=g_debit,
                assigned_reviewer_id=payload.assigned_reviewer_id,
                assigned_checker_id=payload.assigned_checker_id,
                payload={
                    "tally_voucher_id": str(voucher.id),
                    "journal_batch_id": str(batch.id),
                    "voucher_reference": ext_ref,
                },
                submit_immediately=True,
            ),
        )
        voucher.approval_request_id = wf.approval_request_id
        voucher.posting_status = TallyVoucherPostingStatus.PENDING_APPROVAL

        db.add(
            JournalDraftVoucher(
                organization_id=ctx.organization_id,
                batch_id=batch.id,
                tally_connection_id=conn.id,
                tally_voucher_id=voucher.id,
                workflow_instance_id=wf.id,
                voucher_reference=ext_ref,
                voucher_date=v_date,
                narration=narration_body[:950],
                debit_total=g_debit,
                credit_total=g_credit,
                entry_count=len(entries),
                status=JournalBatchStatus.PENDING_REVIEWER,
            )
        )

    batch.status = JournalBatchStatus.PENDING_REVIEWER
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="journal.drafts_generated",
        resource_type="journal_import_batch",
        resource_id=batch.id,
        after_state={"group_count": len(groups), "debit_total": str(batch.debit_total)},
    )
    db.commit()
    db.refresh(batch)
    return batch


def _get_batch_drafts(
    db: Session, *, organization_id: uuid.UUID, batch_id: uuid.UUID
) -> list[JournalDraftVoucher]:
    return list(
        db.scalars(
            select(JournalDraftVoucher)
            .where(
                JournalDraftVoucher.batch_id == batch_id,
                JournalDraftVoucher.organization_id == organization_id,
            )
            .order_by(JournalDraftVoucher.created_at.asc())
        ).all()
    )


def reviewer_approve_batch(
    db: Session,
    *,
    ctx: TenantContext,
    batch_id: uuid.UUID,
    payload: TradeApprovalActionRequest,
) -> JournalImportBatch:
    batch = _get_batch_for_org(db, organization_id=ctx.organization_id, batch_id=batch_id)
    drafts = _get_batch_drafts(db, organization_id=ctx.organization_id, batch_id=batch.id)
    if not drafts:
        raise NotFoundError("No generated journal voucher drafts found for this batch.")

    all_approved = True
    for draft in drafts:
        assert draft.workflow_instance_id is not None
        wf = wf_service.approve_workflow_stage(
            db,
            ctx=ctx,
            instance_id=draft.workflow_instance_id,
            payload=WorkflowDecisionRequest(comment=payload.comment),
        )
        if wf.status == WorkflowStatus.CHECKER_APPROVAL:
            draft.status = JournalBatchStatus.PENDING_CHECKER
            all_approved = False
        else:
            draft.status = JournalBatchStatus.APPROVED

    batch.status = (
        JournalBatchStatus.APPROVED if all_approved else JournalBatchStatus.PENDING_CHECKER
    )
    db.commit()
    db.refresh(batch)
    return batch


def checker_approve_and_post_batch(
    db: Session,
    *,
    ctx: TenantContext,
    batch_id: uuid.UUID,
    payload: TradeApprovalActionRequest,
    idempotency_key: str,
) -> JournalImportBatch:
    batch = _get_batch_for_org(db, organization_id=ctx.organization_id, batch_id=batch_id)
    drafts = _get_batch_drafts(db, organization_id=ctx.organization_id, batch_id=batch.id)
    if not drafts:
        raise NotFoundError("No generated journal voucher drafts found for this batch.")

    any_failed = False
    for idx, draft in enumerate(drafts):
        assert draft.workflow_instance_id is not None
        wf = wf_service.approve_workflow_stage(
            db,
            ctx=ctx,
            instance_id=draft.workflow_instance_id,
            payload=WorkflowDecisionRequest(comment=payload.comment),
        )
        if wf.status != WorkflowStatus.APPROVED:
            raise AppError("Workflow did not reach approved status.", status_code=409)

        executed_wf, _ = wf_executor.execute_workflow_instance(
            db,
            ctx=ctx,
            instance_id=wf.id,
            idempotency_key=f"{idempotency_key}-{idx + 1}",
        )
        if executed_wf.status == WorkflowStatus.FAILED:
            draft.status = JournalBatchStatus.FAILED
            draft.posting_result = {
                "status": "failed",
                "workflow_status": executed_wf.status.value,
            }
            any_failed = True
        else:
            draft.status = JournalBatchStatus.APPROVED
            draft.posting_result = {
                "status": "queued_for_tally",
                "workflow_status": executed_wf.status.value,
            }

    batch.status = JournalBatchStatus.FAILED if any_failed else JournalBatchStatus.APPROVED
    db.commit()
    db.refresh(batch)
    return batch


def reject_batch(
    db: Session,
    *,
    ctx: TenantContext,
    batch_id: uuid.UUID,
    payload: TradeApprovalActionRequest,
) -> JournalImportBatch:
    batch = _get_batch_for_org(db, organization_id=ctx.organization_id, batch_id=batch_id)
    drafts = _get_batch_drafts(db, organization_id=ctx.organization_id, batch_id=batch.id)
    if not drafts:
        raise NotFoundError("No generated journal voucher drafts found for this batch.")

    for draft in drafts:
        assert draft.workflow_instance_id is not None
        wf_service.reject_or_request_correction(
            db,
            ctx=ctx,
            instance_id=draft.workflow_instance_id,
            payload=WorkflowRejectRequest(
                reason=payload.reason or "Rejected during journal review.",
                comment=payload.comment,
            ),
        )
        draft.status = JournalBatchStatus.REJECTED

    batch.status = JournalBatchStatus.REJECTED
    db.commit()
    db.refresh(batch)
    return batch


def sync_batch_posting_status(
    db: Session,
    *,
    ctx: TenantContext,
    batch_id: uuid.UUID,
) -> JournalImportBatch:
    batch = _get_batch_for_org(db, organization_id=ctx.organization_id, batch_id=batch_id)
    drafts = _get_batch_drafts(db, organization_id=ctx.organization_id, batch_id=batch.id)
    for draft in drafts:
        if draft.tally_voucher_id is None:
            continue
        vch = db.scalar(
            select(TallyVoucher).where(
                TallyVoucher.id == draft.tally_voucher_id,
                TallyVoucher.organization_id == ctx.organization_id,
            )
        )
        if vch is None:
            continue
        if vch.posting_status == TallyVoucherPostingStatus.POSTED:
            draft.status = JournalBatchStatus.POSTED
            draft.posting_result = {
                "status": "posted",
                "tally_guid": vch.tally_guid,
                "tally_master_id": vch.tally_master_id,
                "posted_at": vch.posted_at.isoformat() if vch.posted_at else None,
            }
        elif vch.posting_status == TallyVoucherPostingStatus.FAILED:
            draft.status = JournalBatchStatus.FAILED
            draft.posting_result = {"status": "failed"}

    if drafts:
        if all(d.status == JournalBatchStatus.POSTED for d in drafts):
            batch.status = JournalBatchStatus.POSTED
        elif any(d.status == JournalBatchStatus.FAILED for d in drafts):
            batch.status = JournalBatchStatus.FAILED

    db.commit()
    db.refresh(batch)
    return batch


def serialize_journal_batch(
    db: Session, *, batch: JournalImportBatch
) -> JournalImportBatchResponse:
    rows = list(
        db.scalars(
            select(JournalImportRow)
            .where(
                JournalImportRow.batch_id == batch.id,
                JournalImportRow.organization_id == batch.organization_id,
            )
            .order_by(JournalImportRow.row_number.asc())
        ).all()
    )
    drafts = _get_batch_drafts(db, organization_id=batch.organization_id, batch_id=batch.id)
    resp = JournalImportBatchResponse.model_validate(batch)
    resp.rows = rows  # type: ignore[assignment]
    resp.draft_vouchers = drafts  # type: ignore[assignment]
    return resp
