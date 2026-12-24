"""Bank reconciliation engine: XLSX/CSV/PDF ingestion, multi-signal matcher, and settlements."""

from __future__ import annotations

import hashlib
import itertools
import re
import uuid
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.core.financial import round_money
from app.core.security import TenantContext
from app.modules.accounting.automation_service import _fuzzy_score, _resolve_tally_connection
from app.modules.accounting.journal_service import (
    _detect_header_row,
    _load_tabular_sheet,
    _normalize_header_token,
    _parse_date_cell,
    _parse_decimal_cell,
)
from app.modules.audit.service import record_audit_log
from app.modules.documents.engine.pdf_processor import extract_pdf_pages
from app.modules.integrations.models import (
    TallyCommandType,
    TallyJobStatus,
    TallyMasterRecord,
    TallySyncJob,
    TallyVoucher,
    TallyVoucherPostingStatus,
    TallyVoucherType,
)
from app.modules.integrations.tally import service as tally_service
from app.modules.integrations.tally.schemas import TallyVoucherDraftCreate, TallyVoucherEntryInput
from app.modules.organizations.service import verify_company_in_org
from app.modules.reconciliation.models import (
    AccountingReconciliationEntry,
    BankStatementDirection,
    BankStatementImport,
    BankStatementTransaction,
    ReconciliationMatch,
    ReconciliationMatchBankLink,
    ReconciliationMatchEntryLink,
    ReconciliationMatchStatus,
    ReconciliationMatchType,
    ReconciliationRunStatus,
)
from app.modules.reconciliation.schemas import (
    AutoMatchRequest,
    BankStatementImportResponse,
    ManualMatchRequest,
    MatchDecisionRequest,
    ReconciliationMatchResponse,
    ReconciliationWorkspaceResponse,
    SettlementVoucherPrepareRequest,
)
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

BANK_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "date": ("date", "txn date", "transaction date", "value date", "posting date"),
    "description": ("description", "narration", "particulars", "remarks", "details", "memo"),
    "reference": ("reference", "ref", "ref no", "chq ref", "cheque no", "chq no", "ref number"),
    "utr": ("utr", "utr no", "utr number", "rrn"),
    "invoice": ("invoice", "invoice no", "inv no", "bill no"),
    "party": ("party", "party name", "counterparty", "beneficiary", "remitter", "name"),
    "debit": ("debit", "dr", "withdrawal", "withdrawal amt", "debit amt", "paid"),
    "credit": ("credit", "cr", "deposit", "deposit amt", "credit amt", "received"),
    "amount": ("amount", "amt", "txn amount", "transaction amount"),
    "dr_cr": ("dr/cr", "dr_cr", "drcr", "type", "side", "direction"),
    "balance": ("balance", "running balance", "closing balance"),
}

UTR_REGEX = re.compile(
    r"\b(?:UTR[:/\s#-]*([A-Z0-9]{8,22})|(?:NEFT|RTGS|IMPS)[/:_-]([A-Z0-9]{8,22}))\b",
    re.I,
)
INVOICE_CODE_REGEX = re.compile(
    r"\b((?:INV|SLS|PUR|BILL|SYN|VCH|RCP|PAY)[-/][A-Z0-9]+(?:[-/][A-Z0-9]+)*)\b",
    re.I,
)
LEGAL_SUFFIX_REGEX = re.compile(
    r"\b(?:private\s+limited|pvt\.?\s*ltd\.?|limited|ltd\.?|llp|inc\.?|corp\.?|plc)\b",
    re.I,
)


def _extract_narration_signals(
    *,
    description: str,
    explicit_ref: str | None,
    explicit_utr: str | None,
    explicit_invoice: str | None,
    explicit_party: str | None,
) -> dict[str, Any]:
    utr = (explicit_utr or "").strip() or None
    if not utr:
        m = UTR_REGEX.search(description)
        if m:
            utr = (m.group(1) or m.group(2) or "").strip()

    inv_codes: list[str] = []
    if explicit_invoice:
        inv_codes.extend(c.upper() for c in INVOICE_CODE_REGEX.findall(explicit_invoice))
        if not inv_codes and explicit_invoice.strip():
            inv_codes.append(explicit_invoice.strip().upper())
    for source in (explicit_ref or "", description):
        for code in INVOICE_CODE_REGEX.findall(source):
            up = code.upper()
            if up not in inv_codes:
                inv_codes.append(up)

    primary_invoice = inv_codes[0] if inv_codes else None
    ref = (explicit_ref or "").strip() or None
    if not ref and utr:
        ref = utr

    party = (explicit_party or "").strip() or None
    if not party and "/" in description:
        parts = [p.strip() for p in description.split("/") if p.strip()]
        for segment in parts:
            if (
                not re.match(r"^(NEFT|RTGS|IMPS|UPI|UTR)", segment, re.I)
                and not INVOICE_CODE_REGEX.search(segment)
                and not re.fullmatch(r"[A-Z0-9]{10,}", segment)
                and sum(c.isalpha() for c in segment) >= 4
            ):
                party = segment
                break

    return {
        "utr": utr,
        "ref": ref,
        "primary_invoice": primary_invoice,
        "invoice_codes": inv_codes,
        "party": party,
    }


def _infer_bank_columns(columns: list[str]) -> dict[str, str | None]:
    norm_map = {_normalize_header_token(c): c for c in columns}
    mapped: dict[str, str | None] = {k: None for k in BANK_HEADER_ALIASES}
    for field, aliases in BANK_HEADER_ALIASES.items():
        for alias in aliases:
            norm = _normalize_header_token(alias)
            if norm in norm_map:
                mapped[field] = norm_map[norm]
                break
        if mapped[field] is None:
            for ncol, orig in norm_map.items():
                if field == "description" and any(
                    k in ncol for k in ("narrat", "descript", "particul")
                ):
                    mapped[field] = orig
                    break
                if field == "debit" and any(k in ncol for k in ("withdraw", "debit")):
                    mapped[field] = orig
                    break
                if field == "credit" and any(k in ncol for k in ("deposit", "credit")):
                    mapped[field] = orig
                    break
                if field == "utr" and "utr" in ncol:
                    mapped[field] = orig
                    break
    return mapped


def _parse_pdf_bank_lines(file_bytes: bytes) -> list[dict[str, Any]]:
    pages = extract_pdf_pages(file_bytes)
    if not pages or all(p.needs_ocr for p in pages):
        raise AppError(
            message="PDF bank statement contains no extractable tabular text.",
            code="PDF_NOT_EXTRACTABLE",
            status_code=422,
        )

    full_text = "\n".join(p.native_text for p in pages)
    lines = [ln.strip() for ln in full_text.splitlines() if ln.strip()]
    parsed_rows: list[dict[str, Any]] = []

    date_lead = re.compile(r"^(\d{4}-\d{2}-\d{2}|\d{2}[/-]\d{2}[/-]\d{4})\s+(.+)$")
    trailing_dc = re.compile(
        r"^(.+?)\s+(CR|DR|CREDIT|DEBIT)\s+([0-9,]+\.\d{1,2}|[0-9,]+)"
        r"(?:\s+([0-9,]+\.\d{1,2}))?$",
        re.I,
    )
    trailing_two_cols = re.compile(
        r"^(.+?)\s+([0-9,]+\.\d{2}|0\.00|-)\s+([0-9,]+\.\d{2}|0\.00|-)"
        r"(?:\s+([0-9,]+\.\d{2}))?$"
    )

    for ln in lines:
        if "|" in ln:
            parts = [p.strip() for p in ln.split("|")]
            dt, derr = _parse_date_cell(parts[0])
            if dt and not derr and len(parts) >= 4:
                desc = parts[1]
                side_tok = parts[2].upper()
                amt, aerr = _parse_decimal_cell(parts[3])
                if amt and not aerr and amt > 0:
                    direction = (
                        BankStatementDirection.CREDIT
                        if side_tok in ("CR", "CREDIT", "C")
                        else BankStatementDirection.DEBIT
                    )
                    parsed_rows.append(
                        {
                            "txn_date": dt,
                            "description": desc,
                            "direction": direction,
                            "amount": amt,
                            "reference": parts[4] if len(parts) > 4 else None,
                            "balance": None,
                            "raw_row": {"line": ln},
                        }
                    )
                    continue

        dm = date_lead.match(ln)
        if not dm:
            continue
        dt, derr = _parse_date_cell(dm.group(1))
        if dt is None or derr:
            continue
        rest = dm.group(2).strip()

        m_dc = trailing_dc.match(rest)
        if m_dc:
            amt, aerr = _parse_decimal_cell(m_dc.group(3))
            bal, _ = _parse_decimal_cell(m_dc.group(4)) if m_dc.group(4) else (None, None)
            if amt and not aerr and amt > 0:
                dir_val = (
                    BankStatementDirection.CREDIT
                    if m_dc.group(2).upper().startswith("C")
                    else BankStatementDirection.DEBIT
                )
                parsed_rows.append(
                    {
                        "txn_date": dt,
                        "description": m_dc.group(1).strip(),
                        "direction": dir_val,
                        "amount": amt,
                        "reference": None,
                        "balance": bal,
                        "raw_row": {"line": ln},
                    }
                )
                continue

        m_two = trailing_two_cols.match(rest)
        if m_two:
            dr_amt, dr_err = _parse_decimal_cell(m_two.group(2))
            cr_amt, cr_err = _parse_decimal_cell(m_two.group(3))
            bal, _ = _parse_decimal_cell(m_two.group(4)) if m_two.group(4) else (None, None)
            if not dr_err and not cr_err:
                if cr_amt and cr_amt > 0:
                    parsed_rows.append(
                        {
                            "txn_date": dt,
                            "description": m_two.group(1).strip(),
                            "direction": BankStatementDirection.CREDIT,
                            "amount": cr_amt,
                            "reference": None,
                            "balance": bal,
                            "raw_row": {"line": ln},
                        }
                    )
                elif dr_amt and dr_amt > 0:
                    parsed_rows.append(
                        {
                            "txn_date": dt,
                            "description": m_two.group(1).strip(),
                            "direction": BankStatementDirection.DEBIT,
                            "amount": dr_amt,
                            "reference": None,
                            "balance": bal,
                            "raw_row": {"line": ln},
                        }
                    )

    if not parsed_rows:
        raise AppError(
            message="No bank transaction rows could be parsed from extractable PDF text.",
            code="PDF_NO_TRANSACTIONS",
            status_code=422,
        )
    return parsed_rows


def _parse_tabular_bank_rows(*, filename: str, file_bytes: bytes) -> list[dict[str, Any]]:
    table = _load_tabular_sheet(filename=filename, file_bytes=file_bytes)
    hdr_idx, cols = _detect_header_row(table.raw_rows)
    cmap = _infer_bank_columns(cols)
    parsed: list[dict[str, Any]] = []

    for cells in table.raw_rows[hdr_idx + 1 :]:
        row_dict = {col: (cells[i] if i < len(cells) else "") for i, col in enumerate(cols)}
        if not any(str(v).strip() for v in row_dict.values()):
            continue

        dt, derr = _parse_date_cell(row_dict.get(cmap["date"]) if cmap["date"] else None)
        if dt is None or derr:
            continue
        desc = str(row_dict.get(cmap["description"]) or "").strip() if cmap["description"] else ""
        if not desc:
            desc = "Bank transaction"

        direction: BankStatementDirection | None = None
        amount = Decimal("0.0000")
        if cmap["debit"] or cmap["credit"]:
            d_amt, d_err = _parse_decimal_cell(
                row_dict.get(cmap["debit"]) if cmap["debit"] else None
            )
            c_amt, c_err = _parse_decimal_cell(
                row_dict.get(cmap["credit"]) if cmap["credit"] else None
            )
            if d_err or c_err:
                continue
            if c_amt and c_amt > 0:
                direction = BankStatementDirection.CREDIT
                amount = c_amt
            elif d_amt and d_amt > 0:
                direction = BankStatementDirection.DEBIT
                amount = d_amt
        elif cmap["amount"]:
            a_amt, a_err = _parse_decimal_cell(row_dict.get(cmap["amount"]))
            if a_err or a_amt is None or a_amt == 0:
                continue
            side = str(row_dict.get(cmap["dr_cr"]) or "").strip().lower() if cmap["dr_cr"] else ""
            if side in ("cr", "credit", "c"):
                direction = BankStatementDirection.CREDIT
                amount = abs(a_amt)
            elif side in ("dr", "debit", "d") or a_amt < 0:
                direction = BankStatementDirection.DEBIT
                amount = abs(a_amt)
            else:
                direction = BankStatementDirection.CREDIT
                amount = a_amt

        if direction is None or amount <= 0:
            continue

        bal, _ = (
            _parse_decimal_cell(row_dict.get(cmap["balance"])) if cmap["balance"] else (None, None)
        )
        parsed.append(
            {
                "txn_date": dt,
                "description": desc,
                "direction": direction,
                "amount": round_money(amount),
                "reference": (
                    str(row_dict.get(cmap["reference"]) or "").strip() or None
                    if cmap["reference"]
                    else None
                ),
                "utr": (
                    str(row_dict.get(cmap["utr"]) or "").strip() or None if cmap["utr"] else None
                ),
                "invoice": (
                    str(row_dict.get(cmap["invoice"]) or "").strip() or None
                    if cmap["invoice"]
                    else None
                ),
                "party": (
                    str(row_dict.get(cmap["party"]) or "").strip() or None
                    if cmap["party"]
                    else None
                ),
                "balance": bal,
                "raw_row": row_dict,
            }
        )

    if not parsed:
        raise AppError(
            message="No valid bank transactions found in uploaded spreadsheet.",
            code="EMPTY_BANK_STATEMENT",
            status_code=422,
        )
    return parsed


def import_bank_statement(
    db: Session,
    *,
    ctx: TenantContext,
    filename: str,
    file_bytes: bytes,
    tally_connection_id: uuid.UUID | None = None,
    company_id: uuid.UUID | None = None,
    bank_ledger_name: str | None = None,
) -> BankStatementImport:
    if not file_bytes:
        raise AppError("Uploaded bank statement file is empty.", code="EMPTY_FILE", status_code=400)

    validated_company_id = verify_company_in_org(
        db, organization_id=ctx.organization_id, company_id=company_id
    )

    conn = _resolve_tally_connection(
        db, organization_id=ctx.organization_id, requested_conn_id=tally_connection_id
    )
    lower = filename.lower()
    if lower.endswith((".xlsx", ".xlsm", ".csv")):
        fmt = "csv" if lower.endswith(".csv") else "xlsx"
        parsed = _parse_tabular_bank_rows(filename=filename, file_bytes=file_bytes)
    elif lower.endswith(".pdf"):
        fmt = "pdf"
        parsed = _parse_pdf_bank_lines(file_bytes)
    else:
        raise AppError(
            message="Unsupported bank statement format. Upload XLSX, CSV, or extractable PDF.",
            code="UNSUPPORTED_BANK_FORMAT",
            status_code=400,
        )

    stmt = BankStatementImport(
        organization_id=ctx.organization_id,
        company_id=validated_company_id or (conn.company_id if conn else None),
        tally_connection_id=conn.id if conn else None,
        created_by_user_id=ctx.user_id,
        bank_ledger_name=bank_ledger_name.strip() if bank_ledger_name else "HDFC Bank",
        filename=filename,
        file_format=fmt,
        file_size_bytes=len(file_bytes),
        file_sha256=hashlib.sha256(file_bytes).hexdigest(),
        total_transactions=len(parsed),
        matched_transactions=0,
        unmatched_transactions=0,
        duplicate_transactions=0,
        status=ReconciliationRunStatus.UPLOADED,
    )
    db.add(stmt)
    db.flush()

    seen_sigs: dict[tuple[Any, ...], uuid.UUID] = {}
    dup_count = 0

    for idx, item in enumerate(parsed, start=1):
        sig_info = _extract_narration_signals(
            description=str(item["description"]),
            explicit_ref=item.get("reference"),
            explicit_utr=item.get("utr"),
            explicit_invoice=item.get("invoice"),
            explicit_party=item.get("party"),
        )
        dedup_sig = (
            item["txn_date"].isoformat(),
            item["direction"].value,
            f"{item['amount']:.2f}",
            str(item["description"]).strip().lower(),
            (sig_info["utr"] or sig_info["ref"] or "").lower(),
        )
        is_dup = dedup_sig in seen_sigs
        dup_of_id = seen_sigs.get(dedup_sig)

        txn = BankStatementTransaction(
            organization_id=ctx.organization_id,
            statement_id=stmt.id,
            row_number=idx,
            txn_date=item["txn_date"],
            description=str(item["description"]),
            reference_number=sig_info["ref"],
            utr_number=sig_info["utr"],
            invoice_reference=sig_info["primary_invoice"],
            extracted_party_name=sig_info["party"],
            direction=item["direction"],
            amount=item["amount"],
            running_balance=item.get("balance"),
            raw_row={**item.get("raw_row", {}), "_invoice_codes": sig_info["invoice_codes"]},
            is_duplicate=is_dup,
            duplicate_of_txn_id=dup_of_id,
            reconciliation_status="duplicate" if is_dup else "unmatched",
            matched_amount=Decimal("0.0000"),
        )
        db.add(txn)
        db.flush()
        if is_dup:
            dup_count += 1
        else:
            seen_sigs[dedup_sig] = txn.id

    stmt.duplicate_transactions = dup_count
    stmt.unmatched_transactions = len(parsed) - dup_count
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="reconciliation.statement_imported",
        resource_type="bank_statement_import",
        resource_id=stmt.id,
        after_state={
            "filename": stmt.filename,
            "total_transactions": stmt.total_transactions,
            "duplicate_transactions": dup_count,
        },
    )
    db.commit()
    db.refresh(stmt)
    return stmt


def sync_tally_entries_for_reconciliation(
    db: Session,
    *,
    ctx: TenantContext,
    tally_connection_id: uuid.UUID | None = None,
) -> list[AccountingReconciliationEntry]:
    conn = _resolve_tally_connection(
        db, organization_id=ctx.organization_id, requested_conn_id=tally_connection_id
    )
    vch_stmt = select(TallyVoucher).where(TallyVoucher.organization_id == ctx.organization_id)
    if conn is not None:
        vch_stmt = vch_stmt.where(TallyVoucher.connection_id == conn.id)
    vouchers = list(db.scalars(vch_stmt.order_by(TallyVoucher.voucher_date.asc())).all())

    type_map: dict[TallyVoucherType, tuple[str, BankStatementDirection]] = {
        TallyVoucherType.SALES: ("sales_invoice", BankStatementDirection.CREDIT),
        TallyVoucherType.RECEIPT: ("receipt_voucher", BankStatementDirection.CREDIT),
        TallyVoucherType.DEBIT_NOTE: ("debit_note", BankStatementDirection.CREDIT),
        TallyVoucherType.PURCHASE: ("purchase_bill", BankStatementDirection.DEBIT),
        TallyVoucherType.PAYMENT: ("payment_voucher", BankStatementDirection.DEBIT),
        TallyVoucherType.CREDIT_NOTE: ("credit_note", BankStatementDirection.DEBIT),
    }

    for v in vouchers:
        if v.voucher_type not in type_map:
            continue
        source_kind, exp_dir = type_map[v.voucher_type]
        ext_key = f"voucher:{v.id}"
        existing = db.scalar(
            select(AccountingReconciliationEntry).where(
                AccountingReconciliationEntry.organization_id == ctx.organization_id,
                AccountingReconciliationEntry.tally_connection_id == v.connection_id,
                AccountingReconciliationEntry.external_key == ext_key,
            )
        )
        if existing is None:
            db.add(
                AccountingReconciliationEntry(
                    organization_id=ctx.organization_id,
                    tally_connection_id=v.connection_id,
                    tally_voucher_id=v.id,
                    external_key=ext_key,
                    source_kind=source_kind,
                    expected_direction=exp_dir,
                    entry_date=v.voucher_date,
                    voucher_number=v.voucher_number or v.external_reference,
                    reference_number=v.external_reference,
                    party_name=v.party_ledger_name,
                    narration=v.narration,
                    amount=round_money(v.total_amount),
                )
            )
        else:
            existing.entry_date = v.voucher_date
            existing.party_name = v.party_ledger_name
            existing.amount = round_money(v.total_amount)
            existing.reference_number = v.external_reference

    # Also pull outstanding receivables/payables bills from completed Tally sync jobs
    job_stmt = select(TallySyncJob).where(
        TallySyncJob.organization_id == ctx.organization_id,
        TallySyncJob.status == TallyJobStatus.SUCCEEDED,
        TallySyncJob.operation.in_(
            [
                TallyCommandType.FETCH_OUTSTANDING_RECEIVABLES,
                TallyCommandType.FETCH_OUTSTANDING_PAYABLES,
            ]
        ),
    )
    if conn is not None:
        job_stmt = job_stmt.where(TallySyncJob.connection_id == conn.id)
    for job in db.scalars(job_stmt).all():
        payload = job.result_payload or {}
        is_recv = job.operation == TallyCommandType.FETCH_OUTSTANDING_RECEIVABLES
        for bill in payload.get("bills", []):
            b_name = str(bill.get("bill_name") or "").strip()
            b_party = str(bill.get("party_name") or "").strip()
            b_amt = round_money(str(bill.get("closing_balance") or "0"))
            if not b_name or b_amt <= 0:
                continue
            ext_key = f"bill:{job.operation.value}:{b_name}:{b_party}"[:250]
            existing = db.scalar(
                select(AccountingReconciliationEntry).where(
                    AccountingReconciliationEntry.organization_id == ctx.organization_id,
                    AccountingReconciliationEntry.tally_connection_id == job.connection_id,
                    AccountingReconciliationEntry.external_key == ext_key,
                )
            )
            dt, _ = _parse_date_cell(bill.get("bill_date"))
            if existing is None:
                db.add(
                    AccountingReconciliationEntry(
                        organization_id=ctx.organization_id,
                        tally_connection_id=job.connection_id,
                        external_key=ext_key,
                        source_kind="bill_receivable" if is_recv else "bill_payable",
                        expected_direction=(
                            BankStatementDirection.CREDIT
                            if is_recv
                            else BankStatementDirection.DEBIT
                        ),
                        entry_date=dt or date.today(),
                        voucher_number=b_name,
                        reference_number=b_name,
                        party_name=b_party or None,
                        narration=(
                            f"Outstanding {('Receivable' if is_recv else 'Payable')} {b_name}"
                        ),
                        amount=b_amt,
                    )
                )

    db.commit()
    return list(
        db.scalars(
            select(AccountingReconciliationEntry)
            .where(AccountingReconciliationEntry.organization_id == ctx.organization_id)
            .order_by(AccountingReconciliationEntry.entry_date.asc())
        ).all()
    )


def _strip_legal(name: str) -> str:
    cleaned = LEGAL_SUFFIX_REGEX.sub("", name.lower())
    return re.sub(r"[^a-z0-9\s]", " ", cleaned).strip()


def _party_similarity(
    *,
    bank_desc: str,
    bank_party: str | None,
    entry_party: str | None,
) -> float:
    if not entry_party or not entry_party.strip():
        return 0.0
    e_core = _strip_legal(entry_party)
    if not e_core:
        return 0.0
    e_tokens = [t for t in e_core.split() if len(t) >= 2]
    desc_low = _strip_legal(bank_desc)

    candidates: list[str] = []
    if bank_party:
        candidates.append(_strip_legal(bank_party))
    # Direct containment of full distinctive core party name in bank description
    if len(e_core) >= 5 and e_core in desc_low:
        return 0.96

    best = 0.0
    if not candidates and "/" in bank_desc:
        for seg in bank_desc.split("/"):
            sc = _strip_legal(seg)
            if len(sc) >= 4:
                candidates.append(sc)
    if not candidates:
        candidates.append(desc_low)

    for b_core in candidates:
        if not b_core:
            continue
        if b_core == e_core:
            return 1.0
        b_tokens = [t for t in b_core.split() if len(t) >= 2]
        # Conflicting secondary descriptor guard (e.g. "acme industries" vs "acme trading")
        shared = set(b_tokens) & set(e_tokens)
        b_diff = [t for t in b_tokens if t not in shared]
        e_diff = [t for t in e_tokens if t not in shared]
        if shared and b_diff and e_diff:
            diff_sim = max(_fuzzy_score(bt, et) for bt in b_diff for et in e_diff)
            if diff_sim < 0.72:
                best = max(best, 0.35)
                continue
        seq = _fuzzy_score(b_core, e_core)
        tok_ratio = len(shared) / max(len(e_tokens), 1) if e_tokens else 0.0
        best = max(best, seq * 0.6 + tok_ratio * 0.4)
    return round(best, 3)


def _score_pair(
    txn: BankStatementTransaction,
    entry: AccountingReconciliationEntry,
    *,
    max_date_diff_days: int,
) -> dict[str, Any]:
    if txn.direction != entry.expected_direction:
        return {"eligible": False, "score": 0.0}

    bank_invs: set[str] = {c.upper() for c in (txn.raw_row.get("_invoice_codes") or [])}
    if txn.invoice_reference:
        bank_invs.add(txn.invoice_reference.upper())

    entry_invs: set[str] = set()
    for field in (entry.voucher_number, entry.reference_number, entry.narration or ""):
        if field:
            for code in INVOICE_CODE_REGEX.findall(field):
                entry_invs.add(code.upper())
            if field == entry.voucher_number or field == entry.reference_number:
                clean = field.strip().upper()
                if re.search(r"\d", clean) and len(clean) >= 4:
                    entry_invs.add(clean)

    # Disjoint explicit invoice codes -> veto match to protect precision
    if bank_invs and entry_invs and not (bank_invs & entry_invs):
        return {"eligible": False, "score": 0.0, "veto": "disjoint_invoice_codes"}

    invoice_score = 1.0 if (bank_invs & entry_invs) else 0.0

    # UTR / Reference exact match
    utr_score = 0.0
    ref_score = 0.0
    entry_refs = {
        r.strip().upper() for r in (entry.reference_number, entry.voucher_number) if r and r.strip()
    }
    entry_narr_up = (entry.narration or "").upper()
    if txn.utr_number:
        u_up = txn.utr_number.strip().upper()
        if u_up in entry_refs or u_up in entry_narr_up:
            utr_score = 1.0
    if txn.reference_number:
        r_up = txn.reference_number.strip().upper()
        if r_up in entry_refs or r_up in entry_narr_up:
            ref_score = 1.0

    party_score = _party_similarity(
        bank_desc=txn.description,
        bank_party=txn.extracted_party_name,
        entry_party=entry.party_name,
    )
    desc_score = _fuzzy_score(txn.description, entry.narration or entry.party_name or "")

    date_diff = (txn.txn_date - entry.entry_date).days
    abs_date = abs(date_diff)
    has_strong_id = utr_score >= 0.9 or invoice_score >= 0.9 or ref_score >= 0.9
    if abs_date > max_date_diff_days and not has_strong_id:
        return {"eligible": False, "score": 0.0, "veto": "date_out_of_window"}
    if date_diff < -7 and not has_strong_id:
        return {"eligible": False, "score": 0.0, "veto": "payment_before_invoice"}

    if abs_date == 0:
        date_score = 1.0
    elif abs_date <= 3:
        date_score = 0.90
    elif abs_date <= 7:
        date_score = 0.78
    elif abs_date <= 14:
        date_score = 0.62
    elif abs_date <= 30:
        date_score = 0.42
    else:
        date_score = 0.20

    amt_diff = round_money(txn.amount - entry.amount)
    is_partial = False
    if amt_diff == Decimal("0.0000"):
        amount_score = 1.0
    elif Decimal("0.00") < txn.amount < entry.amount:
        is_partial = True
        ratio = float(txn.amount / entry.amount)
        # Strict corroboration gate for partial payments
        if ratio < 0.10 or (not has_strong_id and not (party_score >= 0.88 and abs_date <= 15)):
            return {"eligible": False, "score": 0.0, "veto": "uncorroborated_partial"}
        amount_score = 0.68 if has_strong_id else 0.58
    else:
        # 1-to-1 cannot match bank_amt > entry_amt (handled in 1-to-many pass)
        return {"eligible": False, "score": 0.0, "veto": "bank_exceeds_entry"}

    identity_best = max(utr_score, invoice_score, ref_score)
    # Require at least one corroborating non-amount signal to avoid coincidental amount collision
    if identity_best == 0.0 and party_score < 0.75:
        return {"eligible": False, "score": 0.0, "veto": "no_identity_corroboration"}

    composite = round(
        amount_score * 0.35
        + identity_best * 0.30
        + party_score * 0.22
        + date_score * 0.09
        + desc_score * 0.04,
        4,
    )
    matched_signals: list[str] = []
    if amt_diff == 0:
        matched_signals.append("exact_amount")
    elif is_partial:
        matched_signals.append("partial_payment")
    if utr_score >= 0.9:
        matched_signals.append("utr_match")
    if invoice_score >= 0.9:
        matched_signals.append("invoice_number_match")
    if ref_score >= 0.9:
        matched_signals.append("reference_match")
    if party_score >= 0.80:
        matched_signals.append("party_name_match")
    if abs_date <= 7:
        matched_signals.append("date_proximity")

    return {
        "eligible": True,
        "score": min(composite, 0.999),
        "is_partial": is_partial,
        "amount_diff": amt_diff,
        "date_diff": date_diff,
        "signals": {
            "amount_score": amount_score,
            "utr_score": utr_score,
            "invoice_score": invoice_score,
            "reference_score": ref_score,
            "party_score": party_score,
            "date_score": date_score,
            "description_score": round(desc_score, 3),
        },
        "matched_signals": matched_signals,
    }


def _record_suggested_match(
    db: Session,
    *,
    ctx: TenantContext,
    statement_id: uuid.UUID,
    match_type: ReconciliationMatchType,
    bank_txns: list[BankStatementTransaction],
    entries: list[AccountingReconciliationEntry],
    confidence: float,
    explanation: dict[str, Any],
    bank_ledger_name: str | None,
) -> ReconciliationMatch:
    bank_total = round_money(sum((t.amount for t in bank_txns), Decimal("0.0000")))
    acct_total = round_money(sum((e.amount for e in entries), Decimal("0.0000")))
    amt_diff = round_money(bank_total - acct_total)
    date_diff = min(abs((t.txn_date - e.entry_date).days) for t in bank_txns for e in entries)
    is_partial = bool(amt_diff < Decimal("0.0000"))

    match = ReconciliationMatch(
        organization_id=ctx.organization_id,
        statement_id=statement_id,
        match_type=match_type,
        match_mode="automatic",
        status=ReconciliationMatchStatus.SUGGESTED,
        confidence_score=round(confidence, 4),
        explanation=explanation,
        bank_total_amount=bank_total,
        accounting_total_amount=acct_total,
        amount_difference=amt_diff,
        date_difference_days=date_diff,
        is_partial_payment=is_partial,
        bank_ledger_name=bank_ledger_name,
    )
    db.add(match)
    db.flush()

    for t in bank_txns:
        t.reconciliation_status = "suggested"
        db.add(
            ReconciliationMatchBankLink(
                organization_id=ctx.organization_id,
                match_id=match.id,
                bank_transaction_id=t.id,
                allocated_amount=t.amount,
            )
        )
    for e in entries:
        e.reconciliation_status = "suggested"
        db.add(
            ReconciliationMatchEntryLink(
                organization_id=ctx.organization_id,
                match_id=match.id,
                accounting_entry_id=e.id,
                allocated_amount=min(e.amount, bank_total),
            )
        )
    return match


def _refresh_statement_counters(db: Session, *, stmt: BankStatementImport) -> None:
    txns = list(
        db.scalars(
            select(BankStatementTransaction).where(
                BankStatementTransaction.statement_id == stmt.id,
                BankStatementTransaction.organization_id == stmt.organization_id,
            )
        ).all()
    )
    matched_cnt = sum(
        1
        for t in txns
        if not t.is_duplicate
        and t.reconciliation_status in ("matched", "partial_matched", "settled")
    )
    suggested_cnt = sum(1 for t in txns if t.reconciliation_status == "suggested")
    dup_cnt = sum(1 for t in txns if t.is_duplicate)
    unmatched_cnt = sum(
        1 for t in txns if not t.is_duplicate and t.reconciliation_status == "unmatched"
    )
    stmt.total_transactions = len(txns)
    stmt.matched_transactions = matched_cnt
    stmt.unmatched_transactions = unmatched_cnt
    stmt.duplicate_transactions = dup_cnt
    stmt.summary_metrics = {
        **(stmt.summary_metrics or {}),
        "suggested_transactions": suggested_cnt,
        "matched_transactions": matched_cnt,
        "unmatched_transactions": unmatched_cnt,
        "duplicate_transactions": dup_cnt,
    }


def run_automatic_matching(
    db: Session,
    *,
    ctx: TenantContext,
    payload: AutoMatchRequest,
) -> list[ReconciliationMatch]:
    stmt = db.scalar(
        select(BankStatementImport).where(
            BankStatementImport.id == payload.statement_id,
            BankStatementImport.organization_id == ctx.organization_id,
        )
    )
    if stmt is None:
        raise NotFoundError("Bank statement not found in this organization.")

    # Reset prior unaccepted suggestions idempotently
    prior_suggested = list(
        db.scalars(
            select(ReconciliationMatch).where(
                ReconciliationMatch.organization_id == ctx.organization_id,
                ReconciliationMatch.statement_id == stmt.id,
                ReconciliationMatch.status == ReconciliationMatchStatus.SUGGESTED,
            )
        ).all()
    )
    for m in prior_suggested:
        for blink in db.scalars(
            select(ReconciliationMatchBankLink).where(ReconciliationMatchBankLink.match_id == m.id)
        ).all():
            t = db.scalar(
                select(BankStatementTransaction).where(
                    BankStatementTransaction.id == blink.bank_transaction_id
                )
            )
            if t and not t.is_duplicate and t.reconciliation_status == "suggested":
                t.reconciliation_status = "unmatched"
        for elink in db.scalars(
            select(ReconciliationMatchEntryLink).where(
                ReconciliationMatchEntryLink.match_id == m.id
            )
        ).all():
            e = db.scalar(
                select(AccountingReconciliationEntry).where(
                    AccountingReconciliationEntry.id == elink.accounting_entry_id
                )
            )
            if e and e.reconciliation_status == "suggested":
                e.reconciliation_status = "unmatched"
        db.execute(delete(ReconciliationMatch).where(ReconciliationMatch.id == m.id))
    db.flush()

    open_txns = list(
        db.scalars(
            select(BankStatementTransaction)
            .where(
                BankStatementTransaction.statement_id == stmt.id,
                BankStatementTransaction.organization_id == ctx.organization_id,
                BankStatementTransaction.is_duplicate.is_(False),
                BankStatementTransaction.reconciliation_status == "unmatched",
            )
            .order_by(BankStatementTransaction.row_number.asc())
        ).all()
    )
    open_entries = list(
        db.scalars(
            select(AccountingReconciliationEntry)
            .where(
                AccountingReconciliationEntry.organization_id == ctx.organization_id,
                AccountingReconciliationEntry.reconciliation_status == "unmatched",
            )
            .order_by(AccountingReconciliationEntry.entry_date.asc())
        ).all()
    )

    used_txn_ids: set[uuid.UUID] = set()
    used_entry_ids: set[uuid.UUID] = set()
    created_matches: list[ReconciliationMatch] = []
    ambiguous_count = 0

    def _run_one_to_one_pass(*, allow_partial: bool) -> None:
        nonlocal ambiguous_count
        scored_pairs: list[
            tuple[
                float,
                BankStatementTransaction,
                AccountingReconciliationEntry,
                dict[str, Any],
            ]
        ] = []
        txn_candidates: dict[uuid.UUID, list[tuple[float, uuid.UUID]]] = {}
        entry_candidates: dict[uuid.UUID, list[tuple[float, uuid.UUID]]] = {}

        for txn in open_txns:
            if txn.id in used_txn_ids:
                continue
            for entry in open_entries:
                if entry.id in used_entry_ids:
                    continue
                res = _score_pair(txn, entry, max_date_diff_days=payload.max_date_diff_days)
                if not res["eligible"]:
                    continue
                if bool(res["is_partial"]) != allow_partial:
                    continue
                if res["score"] >= payload.min_confidence:
                    sc = float(res["score"])
                    scored_pairs.append((sc, txn, entry, res))
                    txn_candidates.setdefault(txn.id, []).append((sc, entry.id))
                    entry_candidates.setdefault(entry.id, []).append((sc, txn.id))

        scored_pairs.sort(key=lambda x: x[0], reverse=True)
        for sc, txn, entry, res in scored_pairs:
            if txn.id in used_txn_ids or entry.id in used_entry_ids:
                continue
            t_cands = sorted(txn_candidates.get(txn.id, []), reverse=True)
            e_cands = sorted(entry_candidates.get(entry.id, []), reverse=True)
            t_ambig = (
                len(t_cands) > 1
                and (t_cands[0][0] - t_cands[1][0]) < 0.06
                and res["signals"]["utr_score"] < 0.9
                and res["signals"]["invoice_score"] < 0.9
            )
            e_ambig = (
                len(e_cands) > 1
                and (e_cands[0][0] - e_cands[1][0]) < 0.06
                and res["signals"]["utr_score"] < 0.9
                and res["signals"]["invoice_score"] < 0.9
            )
            if t_ambig or e_ambig:
                ambiguous_count += 1
                continue

            expl = {
                "summary": (
                    f"Matched bank row #{txn.row_number} ({txn.amount:.2f}) to "
                    f"{entry.voucher_number or entry.reference_number or entry.source_kind} "
                    f"({entry.amount:.2f}) via {', '.join(res['matched_signals'])}."
                ),
                "signals": res["signals"],
                "matched_signals": res["matched_signals"],
                "amount_difference": f"{res['amount_diff']:.2f}",
                "date_difference_days": res["date_diff"],
                "is_partial": res["is_partial"],
            }
            m = _record_suggested_match(
                db,
                ctx=ctx,
                statement_id=stmt.id,
                match_type=ReconciliationMatchType.ONE_TO_ONE,
                bank_txns=[txn],
                entries=[entry],
                confidence=sc,
                explanation=expl,
                bank_ledger_name=stmt.bank_ledger_name,
            )
            created_matches.append(m)
            used_txn_ids.add(txn.id)
            used_entry_ids.add(entry.id)

    # Pass 1: 1-to-1 Full Exact-Amount Matches
    _run_one_to_one_pass(allow_partial=False)

    # Pass 2: One Payment to Multiple Accounting Entries (one_to_many)
    rem_txns = [t for t in open_txns if t.id not in used_txn_ids]
    rem_entries = [e for e in open_entries if e.id not in used_entry_ids]

    for txn in rem_txns:
        if txn.id in used_txn_ids:
            continue
        bank_invs = {c.upper() for c in (txn.raw_row.get("_invoice_codes") or [])}
        # First check explicit multi-invoice citations in description
        eligible_for_txn: list[tuple[float, AccountingReconciliationEntry]] = []
        for entry in rem_entries:
            if entry.id in used_entry_ids or entry.expected_direction != txn.direction:
                continue
            if entry.amount >= txn.amount:
                continue
            if abs((txn.txn_date - entry.entry_date).days) > payload.max_date_diff_days:
                continue
            entry_code = (entry.voucher_number or entry.reference_number or "").upper()
            if bank_invs and entry_code and entry_code not in bank_invs:
                continue
            p_sim = _party_similarity(
                bank_desc=txn.description,
                bank_party=txn.extracted_party_name,
                entry_party=entry.party_name,
            )
            inv_hit = entry_code in bank_invs if entry_code else False
            if inv_hit or p_sim >= 0.85:
                eligible_for_txn.append((1.0 if inv_hit else p_sim, entry))

        if len(eligible_for_txn) < 2:
            continue
        eligible_for_txn.sort(key=lambda x: x[0], reverse=True)
        pool = [e for _, e in eligible_for_txn[:12]]
        solutions: list[list[AccountingReconciliationEntry]] = []
        for k in range(2, min(6, len(pool) + 1)):
            for combo in itertools.combinations(pool, k):
                if round_money(sum((c.amount for c in combo), Decimal("0"))) == txn.amount:
                    solutions.append(list(combo))
            if len(solutions) > 1:
                break

        if len(solutions) == 1:
            chosen = solutions[0]
            avg_sim = sum(
                _party_similarity(
                    bank_desc=txn.description,
                    bank_party=txn.extracted_party_name,
                    entry_party=e.party_name,
                )
                for e in chosen
            ) / len(chosen)
            inv_hits = sum(
                1
                for e in chosen
                if (e.voucher_number or e.reference_number or "").upper() in bank_invs
            )
            conf = round(min(0.84 + 0.08 * (inv_hits / len(chosen)) + 0.06 * avg_sim, 0.98), 4)
            expl = {
                "summary": (
                    f"Single bank payment #{txn.row_number} ({txn.amount:.2f}) matches sum of "
                    f"{len(chosen)} accounting entries: "
                    f"{', '.join((e.voucher_number or str(e.amount)) for e in chosen)}."
                ),
                "matched_signals": ["exact_subset_sum", "party_or_invoice_bundle"],
                "entry_count": len(chosen),
            }
            m = _record_suggested_match(
                db,
                ctx=ctx,
                statement_id=stmt.id,
                match_type=ReconciliationMatchType.ONE_TO_MANY,
                bank_txns=[txn],
                entries=chosen,
                confidence=conf,
                explanation=expl,
                bank_ledger_name=stmt.bank_ledger_name,
            )
            created_matches.append(m)
            used_txn_ids.add(txn.id)
            for ce in chosen:
                used_entry_ids.add(ce.id)
        elif len(solutions) > 1:
            ambiguous_count += 1

    # Pass 3: Multiple Payments to One Accounting Entry (many_to_one)
    rem_txns = [t for t in open_txns if t.id not in used_txn_ids]
    rem_entries = [e for e in open_entries if e.id not in used_entry_ids]

    for entry in rem_entries:
        if entry.id in used_entry_ids:
            continue
        e_code = (entry.voucher_number or entry.reference_number or "").upper()
        cand_txns: list[tuple[float, BankStatementTransaction]] = []
        for txn in rem_txns:
            if txn.id in used_txn_ids or txn.direction != entry.expected_direction:
                continue
            if txn.amount >= entry.amount:
                continue
            if abs((txn.txn_date - entry.entry_date).days) > payload.max_date_diff_days:
                continue
            t_invs = {c.upper() for c in (txn.raw_row.get("_invoice_codes") or [])}
            if t_invs and e_code and e_code not in t_invs:
                continue
            inv_hit = bool(e_code and e_code in t_invs)
            p_sim = _party_similarity(
                bank_desc=txn.description,
                bank_party=txn.extracted_party_name,
                entry_party=entry.party_name,
            )
            if inv_hit or p_sim >= 0.85:
                cand_txns.append((1.0 if inv_hit else p_sim, txn))

        if len(cand_txns) < 2:
            continue
        cand_txns.sort(key=lambda x: x[0], reverse=True)
        t_pool = [t for _, t in cand_txns[:12]]
        solutions_t: list[list[BankStatementTransaction]] = []
        for k in range(2, min(6, len(t_pool) + 1)):
            for combo_t in itertools.combinations(t_pool, k):
                if round_money(sum((c.amount for c in combo_t), Decimal("0"))) == entry.amount:
                    solutions_t.append(list(combo_t))
            if len(solutions_t) > 1:
                break

        if len(solutions_t) == 1:
            chosen_t = solutions_t[0]
            expl = {
                "summary": (
                    f"{len(chosen_t)} bank payments totaling {entry.amount:.2f} match "
                    f"{entry.voucher_number or entry.reference_number or entry.party_name}."
                ),
                "matched_signals": ["multi_payment_exact_sum", "party_or_invoice_match"],
                "payment_count": len(chosen_t),
            }
            m = _record_suggested_match(
                db,
                ctx=ctx,
                statement_id=stmt.id,
                match_type=ReconciliationMatchType.MANY_TO_ONE,
                bank_txns=chosen_t,
                entries=[entry],
                confidence=0.90,
                explanation=expl,
                bank_ledger_name=stmt.bank_ledger_name,
            )
            created_matches.append(m)
            for ct in chosen_t:
                used_txn_ids.add(ct.id)
            used_entry_ids.add(entry.id)
        elif len(solutions_t) > 1:
            ambiguous_count += 1

    # Pass 4: 1-to-1 Partial Payment Matches
    _run_one_to_one_pass(allow_partial=True)

    stmt.status = ReconciliationRunStatus.MATCHED
    stmt.summary_metrics = {
        **(stmt.summary_metrics or {}),
        "ambiguous_skipped": ambiguous_count,
        "last_auto_match_count": len(created_matches),
    }
    _refresh_statement_counters(db, stmt=stmt)
    db.commit()
    return created_matches


def create_manual_match(
    db: Session,
    *,
    ctx: TenantContext,
    payload: ManualMatchRequest,
) -> ReconciliationMatch:
    txns = list(
        db.scalars(
            select(BankStatementTransaction).where(
                BankStatementTransaction.organization_id == ctx.organization_id,
                BankStatementTransaction.id.in_(payload.bank_transaction_ids),
            )
        ).all()
    )
    entries = list(
        db.scalars(
            select(AccountingReconciliationEntry).where(
                AccountingReconciliationEntry.organization_id == ctx.organization_id,
                AccountingReconciliationEntry.id.in_(payload.accounting_entry_ids),
            )
        ).all()
    )
    if len(txns) != len(payload.bank_transaction_ids):
        raise NotFoundError("One or more bank transactions not found in this organization.")
    if len(entries) != len(payload.accounting_entry_ids):
        raise NotFoundError("One or more accounting entries not found in this organization.")
    if len(txns) > 1 and len(entries) > 1:
        raise AppError(
            "Select either 1 bank row to N entries, N bank rows to 1 entry, or 1 to 1.",
            status_code=422,
        )

    if len(txns) == 1 and len(entries) == 1:
        m_type = ReconciliationMatchType.ONE_TO_ONE
    elif len(txns) == 1:
        m_type = ReconciliationMatchType.ONE_TO_MANY
    else:
        m_type = ReconciliationMatchType.MANY_TO_ONE

    stmt_id = payload.statement_id or txns[0].statement_id
    stmt = db.scalar(select(BankStatementImport).where(BankStatementImport.id == stmt_id))

    bank_total = round_money(sum((t.amount for t in txns), Decimal("0.0000")))
    acct_total = round_money(sum((e.amount for e in entries), Decimal("0.0000")))
    amt_diff = round_money(bank_total - acct_total)
    date_diff = min(abs((t.txn_date - e.entry_date).days) for t in txns for e in entries)
    is_partial = bank_total < acct_total

    match = ReconciliationMatch(
        organization_id=ctx.organization_id,
        statement_id=stmt_id,
        match_type=m_type,
        match_mode="manual",
        status=ReconciliationMatchStatus.ACCEPTED,
        confidence_score=1.0,
        explanation={
            "summary": payload.notes or "Manually matched by accountant.",
            "matched_signals": ["manual_selection"],
            "amount_difference": f"{amt_diff:.2f}",
            "date_difference_days": date_diff,
        },
        bank_total_amount=bank_total,
        accounting_total_amount=acct_total,
        amount_difference=amt_diff,
        date_difference_days=date_diff,
        is_partial_payment=is_partial,
        bank_ledger_name=(
            payload.bank_ledger_name or (stmt.bank_ledger_name if stmt else "HDFC Bank")
        ),
    )
    db.add(match)
    db.flush()

    for t in txns:
        t.reconciliation_status = "partial_matched" if is_partial else "matched"
        t.matched_amount = t.amount
        db.add(
            ReconciliationMatchBankLink(
                organization_id=ctx.organization_id,
                match_id=match.id,
                bank_transaction_id=t.id,
                allocated_amount=t.amount,
            )
        )
    for e in entries:
        e.reconciliation_status = "partial_matched" if is_partial else "matched"
        e.matched_amount = min(e.amount, bank_total)
        db.add(
            ReconciliationMatchEntryLink(
                organization_id=ctx.organization_id,
                match_id=match.id,
                accounting_entry_id=e.id,
                allocated_amount=min(e.amount, bank_total),
            )
        )

    if stmt:
        _refresh_statement_counters(db, stmt=stmt)
    db.commit()
    db.refresh(match)
    return match


def _get_match_for_org(
    db: Session, *, organization_id: uuid.UUID, match_id: uuid.UUID
) -> ReconciliationMatch:
    m = db.scalar(
        select(ReconciliationMatch).where(
            ReconciliationMatch.id == match_id,
            ReconciliationMatch.organization_id == organization_id,
        )
    )
    if m is None:
        raise NotFoundError("Reconciliation match not found in this organization.")
    return m


def _linked_items_for_match(
    db: Session, *, match: ReconciliationMatch
) -> tuple[list[BankStatementTransaction], list[AccountingReconciliationEntry]]:
    b_ids = list(
        db.scalars(
            select(ReconciliationMatchBankLink.bank_transaction_id).where(
                ReconciliationMatchBankLink.match_id == match.id
            )
        ).all()
    )
    e_ids = list(
        db.scalars(
            select(ReconciliationMatchEntryLink.accounting_entry_id).where(
                ReconciliationMatchEntryLink.match_id == match.id
            )
        ).all()
    )
    txns = (
        list(
            db.scalars(
                select(BankStatementTransaction).where(BankStatementTransaction.id.in_(b_ids))
            ).all()
        )
        if b_ids
        else []
    )
    entries = (
        list(
            db.scalars(
                select(AccountingReconciliationEntry).where(
                    AccountingReconciliationEntry.id.in_(e_ids)
                )
            ).all()
        )
        if e_ids
        else []
    )
    return txns, entries


def accept_match(db: Session, *, ctx: TenantContext, match_id: uuid.UUID) -> ReconciliationMatch:
    match = _get_match_for_org(db, organization_id=ctx.organization_id, match_id=match_id)
    if match.status != ReconciliationMatchStatus.SUGGESTED:
        raise ConflictError(f"Cannot accept match in '{match.status.value}' status.")

    txns, entries = _linked_items_for_match(db, match=match)
    target_status = "partial_matched" if match.is_partial_payment else "matched"
    for t in txns:
        t.reconciliation_status = target_status
        t.matched_amount = t.amount
    for e in entries:
        e.reconciliation_status = target_status
        e.matched_amount = min(e.amount, match.bank_total_amount)

    match.status = ReconciliationMatchStatus.ACCEPTED
    if match.statement_id:
        stmt = db.scalar(
            select(BankStatementImport).where(BankStatementImport.id == match.statement_id)
        )
        if stmt:
            _refresh_statement_counters(db, stmt=stmt)
    db.commit()
    db.refresh(match)
    return match


def reject_match(
    db: Session, *, ctx: TenantContext, match_id: uuid.UUID, payload: MatchDecisionRequest
) -> ReconciliationMatch:
    match = _get_match_for_org(db, organization_id=ctx.organization_id, match_id=match_id)
    if match.status in (ReconciliationMatchStatus.POSTED, ReconciliationMatchStatus.APPROVED):
        raise ConflictError("Cannot reject an already approved or posted settlement.")

    txns, entries = _linked_items_for_match(db, match=match)
    for t in txns:
        if not t.is_duplicate:
            t.reconciliation_status = "unmatched"
            t.matched_amount = Decimal("0.0000")
    for e in entries:
        e.reconciliation_status = "unmatched"
        e.matched_amount = Decimal("0.0000")

    match.status = ReconciliationMatchStatus.REJECTED
    match.explanation = {**(match.explanation or {}), "rejection_reason": payload.reason}
    if match.statement_id:
        stmt = db.scalar(
            select(BankStatementImport).where(BankStatementImport.id == match.statement_id)
        )
        if stmt:
            _refresh_statement_counters(db, stmt=stmt)
    db.commit()
    db.refresh(match)
    return match


def _ensure_recon_workflow_definition(db: Session, *, ctx: TenantContext) -> WorkflowDefinition:
    existing = db.scalar(
        select(WorkflowDefinition).where(
            WorkflowDefinition.organization_id == ctx.organization_id,
            WorkflowDefinition.code == "bank-reconciliation-settlement",
        )
    )
    if existing is not None:
        return existing

    return wf_service.create_workflow_definition(
        db,
        ctx=ctx,
        payload=WorkflowDefinitionCreate(
            name="Bank Reconciliation Settlement Approval",
            code="bank-reconciliation-settlement",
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
                    task_name="Post Bank Settlement Voucher to Tally",
                    task_type="tally_post",
                    sequence_order=2,
                    max_retries=1,
                    timeout_seconds=30,
                ),
            ],
        ),
    )


def create_missing_settlement_ledgers(
    db: Session,
    *,
    ctx: TenantContext,
    match_id: uuid.UUID,
    payload: SettlementVoucherPrepareRequest,
) -> ReconciliationMatch:
    """Queue creation of missing bank/party settlement ledgers in TallyPrime."""
    match = _get_match_for_org(db, organization_id=ctx.organization_id, match_id=match_id)
    txns, entries = _linked_items_for_match(db, match=match)
    if not txns or not entries:
        raise AppError("Match has no linked bank or accounting items.", status_code=422)

    stmt = (
        db.scalar(select(BankStatementImport).where(BankStatementImport.id == match.statement_id))
        if match.statement_id
        else None
    )
    conn = _resolve_tally_connection(
        db,
        organization_id=ctx.organization_id,
        requested_conn_id=(
            entries[0].tally_connection_id or (stmt.tally_connection_id if stmt else None)
        ),
    )
    if conn is None:
        raise NotFoundError("No active Tally connection found for organization.")

    ledgers_by_low = {
        m.name.strip().lower(): m.name
        for m in db.scalars(
            select(TallyMasterRecord).where(
                TallyMasterRecord.organization_id == ctx.organization_id,
                TallyMasterRecord.connection_id == conn.id,
                TallyMasterRecord.master_type == "ledger",
            )
        ).all()
    }
    raw_bank = (payload.bank_ledger_name or match.bank_ledger_name or "HDFC Bank").strip()
    raw_party = (payload.party_ledger_name or entries[0].party_name or "").strip()
    is_receipt = txns[0].direction == BankStatementDirection.CREDIT

    missing: list[dict[str, Any]] = []
    if raw_bank and raw_bank.lower() not in ledgers_by_low:
        missing.append(
            {
                "name": raw_bank,
                "parent_name": "Cash-in-Hand" if "cash" in raw_bank.lower() else "Bank Accounts",
            }
        )
    if raw_party and raw_party.lower() not in ledgers_by_low:
        missing.append(
            {
                "name": raw_party,
                "parent_name": "Sundry Debtors" if is_receipt else "Sundry Creditors",
            }
        )
    if not missing:
        explanation = dict(match.explanation or {})
        if explanation.get("ledger_creation_status") == "creating_ledgers":
            explanation["ledger_creation_status"] = "ready"
            explanation.pop("ledger_creation_error", None)
            match.explanation = explanation
            db.commit()
            db.refresh(match)
        return match

    job = tally_service.queue_ledger_creation_job(
        db,
        ctx=ctx,
        connection_id=conn.id,
        ledgers=missing,
        reconciliation_match_id=match.id,
    )
    explanation = dict(match.explanation or {})
    explanation["ledger_creation_job_id"] = str(job.id)
    explanation["ledger_creation_status"] = "creating_ledgers"
    explanation.pop("ledger_creation_error", None)
    match.explanation = explanation
    db.commit()
    db.refresh(match)
    return match


def prepare_settlement_voucher(
    db: Session,
    *,
    ctx: TenantContext,
    match_id: uuid.UUID,
    payload: SettlementVoucherPrepareRequest,
) -> ReconciliationMatch:
    match = _get_match_for_org(db, organization_id=ctx.organization_id, match_id=match_id)
    if match.status != ReconciliationMatchStatus.ACCEPTED:
        raise AppError(
            message="Match must be explicitly accepted before preparing a settlement voucher.",
            code="MATCH_NOT_ACCEPTED",
            status_code=422,
        )

    txns, entries = _linked_items_for_match(db, match=match)
    if not txns or not entries:
        raise AppError("Match has no linked bank or accounting items.", status_code=422)

    stmt = (
        db.scalar(select(BankStatementImport).where(BankStatementImport.id == match.statement_id))
        if match.statement_id
        else None
    )
    conn = _resolve_tally_connection(
        db,
        organization_id=ctx.organization_id,
        requested_conn_id=(
            entries[0].tally_connection_id or (stmt.tally_connection_id if stmt else None)
        ),
    )
    if conn is None:
        raise NotFoundError("No active Tally connection found for organization.")

    ledgers_by_low = {
        m.name.strip().lower(): m.name
        for m in db.scalars(
            select(TallyMasterRecord).where(
                TallyMasterRecord.organization_id == ctx.organization_id,
                TallyMasterRecord.connection_id == conn.id,
                TallyMasterRecord.master_type == "ledger",
            )
        ).all()
    }
    raw_bank = payload.bank_ledger_name or match.bank_ledger_name or "HDFC Bank"
    bank_ledger = ledgers_by_low.get(raw_bank.strip().lower())
    raw_party = payload.party_ledger_name or entries[0].party_name or ""
    party_ledger = ledgers_by_low.get(raw_party.strip().lower())
    if not bank_ledger or not party_ledger:
        raise AppError(
            message=(
                f"Settlement ledgers must exist in synced Tally Chart of Accounts "
                f"(bank='{raw_bank}', party='{raw_party}')."
            ),
            code="UNKNOWN_SETTLEMENT_LEDGER",
            status_code=422,
        )

    settled_amt = round_money(match.bank_total_amount)
    is_receipt = txns[0].direction == BankStatementDirection.CREDIT
    vch_type = TallyVoucherType.RECEIPT if is_receipt else TallyVoucherType.PAYMENT
    # Receipt: Dr Bank / Cr Customer Party; Payment: Dr Vendor Party / Cr Bank
    v_entries = [
        TallyVoucherEntryInput(ledger_name=bank_ledger, amount=settled_amt, is_debit=is_receipt),
        TallyVoucherEntryInput(
            ledger_name=party_ledger, amount=settled_amt, is_debit=not is_receipt
        ),
    ]
    ext_ref = f"RECON-{str(match.id)[:8].upper()}"
    v_date = max(t.txn_date for t in txns)
    narration = (
        payload.narration
        or f"Bank settlement ({match.match_type.value}) for {party_ledger}: {ext_ref}"
    )

    voucher = tally_service.create_draft_voucher(
        db,
        ctx=ctx,
        payload=TallyVoucherDraftCreate(
            connection_id=conn.id,
            company_id=conn.company_id,
            voucher_type=vch_type,
            external_reference=ext_ref,
            voucher_date=v_date,
            party_ledger_name=party_ledger,
            narration=narration,
            total_amount=settled_amt,
            gst_applicable=False,
            entries=v_entries,
            request_approval=False,
        ),
    )

    defn = _ensure_recon_workflow_definition(db, ctx=ctx)
    wf = wf_service.create_workflow_instance(
        db,
        ctx=ctx,
        payload=WorkflowInstanceCreate(
            definition_id=defn.id,
            company_id=conn.company_id,
            resource_type="tally_voucher",
            resource_id=voucher.id,
            title=f"Settlement {vch_type.value} ({ext_ref}): {party_ledger}",
            amount=settled_amt,
            assigned_reviewer_id=payload.assigned_reviewer_id,
            assigned_checker_id=payload.assigned_checker_id,
            payload={"tally_voucher_id": str(voucher.id), "reconciliation_match_id": str(match.id)},
            submit_immediately=True,
        ),
    )
    voucher.approval_request_id = wf.approval_request_id
    voucher.posting_status = TallyVoucherPostingStatus.PENDING_APPROVAL

    match.bank_ledger_name = bank_ledger
    match.tally_voucher_id = voucher.id
    match.workflow_instance_id = wf.id
    match.status = ReconciliationMatchStatus.PENDING_REVIEWER
    db.commit()
    db.refresh(match)
    return match


def reviewer_approve_match(
    db: Session, *, ctx: TenantContext, match_id: uuid.UUID, payload: MatchDecisionRequest
) -> ReconciliationMatch:
    match = _get_match_for_org(db, organization_id=ctx.organization_id, match_id=match_id)
    if match.workflow_instance_id is None:
        raise NotFoundError("Settlement workflow not initiated for this match.")
    wf = wf_service.approve_workflow_stage(
        db,
        ctx=ctx,
        instance_id=match.workflow_instance_id,
        payload=WorkflowDecisionRequest(comment=payload.comment),
    )
    match.status = (
        ReconciliationMatchStatus.PENDING_CHECKER
        if wf.status == WorkflowStatus.CHECKER_APPROVAL
        else ReconciliationMatchStatus.APPROVED
    )
    db.commit()
    db.refresh(match)
    return match


def checker_approve_and_post_match(
    db: Session,
    *,
    ctx: TenantContext,
    match_id: uuid.UUID,
    payload: MatchDecisionRequest,
    idempotency_key: str,
) -> ReconciliationMatch:
    match = _get_match_for_org(db, organization_id=ctx.organization_id, match_id=match_id)
    if match.workflow_instance_id is None:
        raise NotFoundError("Settlement workflow not initiated for this match.")
    wf = wf_service.approve_workflow_stage(
        db,
        ctx=ctx,
        instance_id=match.workflow_instance_id,
        payload=WorkflowDecisionRequest(comment=payload.comment),
    )
    if wf.status != WorkflowStatus.APPROVED:
        raise AppError("Workflow did not reach approved status.", status_code=409)

    executed_wf, _ = wf_executor.execute_workflow_instance(
        db,
        ctx=ctx,
        instance_id=wf.id,
        idempotency_key=idempotency_key,
    )
    if executed_wf.status == WorkflowStatus.FAILED:
        match.status = ReconciliationMatchStatus.FAILED
        match.posting_result = {"status": "failed", "workflow_status": executed_wf.status.value}
    else:
        match.status = ReconciliationMatchStatus.APPROVED
        match.posting_result = {
            "status": "queued_for_tally",
            "workflow_status": executed_wf.status.value,
        }
    db.commit()
    db.refresh(match)
    return match


def reject_settlement_workflow(
    db: Session, *, ctx: TenantContext, match_id: uuid.UUID, payload: MatchDecisionRequest
) -> ReconciliationMatch:
    match = _get_match_for_org(db, organization_id=ctx.organization_id, match_id=match_id)
    if match.workflow_instance_id:
        wf_service.reject_or_request_correction(
            db,
            ctx=ctx,
            instance_id=match.workflow_instance_id,
            payload=WorkflowRejectRequest(
                reason=payload.reason or "Rejected during settlement review.",
                comment=payload.comment,
            ),
        )
    return reject_match(db, ctx=ctx, match_id=match_id, payload=payload)


def sync_match_posting_status(
    db: Session, *, ctx: TenantContext, match_id: uuid.UUID
) -> ReconciliationMatch:
    match = _get_match_for_org(db, organization_id=ctx.organization_id, match_id=match_id)
    if match.tally_voucher_id is None:
        return match
    vch = db.scalar(
        select(TallyVoucher).where(
            TallyVoucher.id == match.tally_voucher_id,
            TallyVoucher.organization_id == ctx.organization_id,
        )
    )
    if vch is None:
        return match
    if vch.posting_status == TallyVoucherPostingStatus.POSTED:
        match.status = ReconciliationMatchStatus.POSTED
        match.posting_result = {
            "status": "posted",
            "tally_guid": vch.tally_guid,
            "tally_master_id": vch.tally_master_id,
            "posted_at": vch.posted_at.isoformat() if vch.posted_at else None,
        }
        txns, entries = _linked_items_for_match(db, match=match)
        for t in txns:
            t.reconciliation_status = "settled"
        for e in entries:
            if not match.is_partial_payment:
                e.reconciliation_status = "settled"
    elif vch.posting_status == TallyVoucherPostingStatus.FAILED:
        match.status = ReconciliationMatchStatus.FAILED
        match.posting_result = {"status": "failed"}
    db.commit()
    db.refresh(match)
    return match


def serialize_match(db: Session, *, match: ReconciliationMatch) -> ReconciliationMatchResponse:
    txns, entries = _linked_items_for_match(db, match=match)
    resp = ReconciliationMatchResponse.model_validate(match)
    resp.bank_transactions = txns  # type: ignore[assignment]
    resp.accounting_entries = entries  # type: ignore[assignment]
    return resp


def serialize_statement(db: Session, *, stmt: BankStatementImport) -> BankStatementImportResponse:
    txns = list(
        db.scalars(
            select(BankStatementTransaction)
            .where(
                BankStatementTransaction.statement_id == stmt.id,
                BankStatementTransaction.organization_id == stmt.organization_id,
            )
            .order_by(BankStatementTransaction.row_number.asc())
        ).all()
    )
    resp = BankStatementImportResponse.model_validate(stmt)
    resp.transactions = txns  # type: ignore[assignment]
    return resp


def get_workspace_state(
    db: Session,
    *,
    ctx: TenantContext,
    statement_id: uuid.UUID | None = None,
) -> ReconciliationWorkspaceResponse:
    if statement_id is not None:
        stmt = db.scalar(
            select(BankStatementImport).where(
                BankStatementImport.id == statement_id,
                BankStatementImport.organization_id == ctx.organization_id,
            )
        )
        if stmt is None:
            raise NotFoundError("Bank statement not found in this organization.")
    else:
        stmt = db.scalar(
            select(BankStatementImport)
            .where(BankStatementImport.organization_id == ctx.organization_id)
            .order_by(BankStatementImport.created_at.desc())
        )

    txns: list[BankStatementTransaction] = []
    matches: list[ReconciliationMatch] = []
    if stmt is not None:
        txns = list(
            db.scalars(
                select(BankStatementTransaction)
                .where(
                    BankStatementTransaction.statement_id == stmt.id,
                    BankStatementTransaction.organization_id == ctx.organization_id,
                )
                .order_by(BankStatementTransaction.row_number.asc())
            ).all()
        )
        matches = list(
            db.scalars(
                select(ReconciliationMatch)
                .where(
                    ReconciliationMatch.statement_id == stmt.id,
                    ReconciliationMatch.organization_id == ctx.organization_id,
                )
                .order_by(ReconciliationMatch.created_at.desc())
            ).all()
        )
        dirty_matches = False
        for m in matches:
            expl = dict(m.explanation or {})
            if expl.get("ledger_creation_status") != "creating_ledgers":
                continue
            job_id_str = expl.get("ledger_creation_job_id")
            if not job_id_str:
                continue
            try:
                job_uuid = uuid.UUID(str(job_id_str))
            except ValueError:
                continue
            job = db.scalar(select(TallySyncJob).where(TallySyncJob.id == job_uuid))
            if job is None:
                continue
            if job.status == TallyJobStatus.SUCCEEDED:
                expl["ledger_creation_status"] = "ready"
                expl.pop("ledger_creation_error", None)
                m.explanation = expl
                dirty_matches = True
            elif job.status in (TallyJobStatus.FAILED, TallyJobStatus.DEAD_LETTER):
                expl["ledger_creation_status"] = "failed"
                expl["ledger_creation_error"] = job.error_message
                m.explanation = expl
                dirty_matches = True
        if dirty_matches:
            db.commit()

    entries = list(
        db.scalars(
            select(AccountingReconciliationEntry)
            .where(AccountingReconciliationEntry.organization_id == ctx.organization_id)
            .order_by(AccountingReconciliationEntry.entry_date.asc())
        ).all()
    )

    partial_count = sum(1 for m in matches if m.is_partial_payment)
    multi_pay_count = sum(1 for m in matches if m.match_type == ReconciliationMatchType.MANY_TO_ONE)
    summary = {
        "matched_count": sum(
            1
            for m in matches
            if m.status
            in (
                ReconciliationMatchStatus.ACCEPTED,
                ReconciliationMatchStatus.PENDING_REVIEWER,
                ReconciliationMatchStatus.PENDING_CHECKER,
                ReconciliationMatchStatus.APPROVED,
                ReconciliationMatchStatus.POSTED,
            )
        ),
        "suggested_count": sum(
            1 for m in matches if m.status == ReconciliationMatchStatus.SUGGESTED
        ),
        "unmatched_bank_count": sum(
            1 for t in txns if not t.is_duplicate and t.reconciliation_status == "unmatched"
        ),
        "unmatched_accounting_count": sum(
            1 for e in entries if e.reconciliation_status == "unmatched"
        ),
        "duplicate_bank_count": sum(1 for t in txns if t.is_duplicate),
        "partial_payment_count": partial_count,
        "many_to_one_count": multi_pay_count,
    }

    return ReconciliationWorkspaceResponse(
        statement=serialize_statement(db, stmt=stmt) if stmt else None,
        bank_transactions=txns,  # type: ignore[arg-type]
        accounting_entries=entries,  # type: ignore[arg-type]
        matches=[serialize_match(db, match=m) for m in matches],
        summary=summary,
    )
