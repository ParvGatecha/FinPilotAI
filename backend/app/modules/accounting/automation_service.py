"""Sales & Purchase automation service bridging Document Intelligence, Tally, and Approvals."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import uuid
from datetime import date
from decimal import Decimal
from difflib import SequenceMatcher
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import AppError, ConflictError, ForbiddenError, NotFoundError
from app.core.financial import round_money
from app.core.security import ALL_PERMISSIONS, Role, TenantContext
from app.modules.accounting.models import (
    AccountingInterpretation,
    EWayBillRecord,
    IngestionChannelConfig,
    IngestionChannelType,
    TradeFlowSide,
    TradeOrderRecord,
    TradeTransaction,
    TradeTransactionStatus,
)
from app.modules.accounting.schemas import (
    CreateMissingLedgersRequest,
    EmailIngestionPayload,
    IngestionChannelConfigUpsert,
    RetryTallyPostRequest,
    TradeApprovalActionRequest,
    TradeMappingUpdateRequest,
    TradeTransactionResponse,
    WhatsAppIngestionPayload,
)
from app.modules.audit.service import record_audit_log
from app.modules.documents import service as doc_service
from app.modules.documents.engine.llm_provider import LLMExtractor
from app.modules.documents.engine.ocr_engine import OCREngine
from app.modules.documents.models import DocumentRecord, DocumentType
from app.modules.integrations.models import (
    TallyConnection,
    TallyMasterRecord,
    TallySyncJob,
    TallyVoucher,
    TallyVoucherPostingStatus,
    TallyVoucherType,
)
from app.modules.integrations.tally import service as tally_service
from app.modules.integrations.tally.schemas import (
    TallyVoucherDraftCreate,
    TallyVoucherEntryInput,
)
from app.modules.integrations.tally.xml_codec import state_name_from_gstin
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

DOCUMENT_INTERPRETATION_MAP: dict[
    DocumentType, tuple[AccountingInterpretation, TradeFlowSide, TallyVoucherType | None]
] = {
    DocumentType.SALES_INVOICE: (
        AccountingInterpretation.LEDGER_VOUCHER,
        TradeFlowSide.SALES,
        TallyVoucherType.SALES,
    ),
    DocumentType.PURCHASE_INVOICE: (
        AccountingInterpretation.LEDGER_VOUCHER,
        TradeFlowSide.PURCHASE,
        TallyVoucherType.PURCHASE,
    ),
    DocumentType.CREDIT_NOTE: (
        AccountingInterpretation.LEDGER_VOUCHER,
        TradeFlowSide.SALES,
        TallyVoucherType.CREDIT_NOTE,
    ),
    DocumentType.DEBIT_NOTE: (
        AccountingInterpretation.LEDGER_VOUCHER,
        TradeFlowSide.PURCHASE,
        TallyVoucherType.DEBIT_NOTE,
    ),
    DocumentType.SALES_ORDER: (
        AccountingInterpretation.ORDER_RECORD,
        TradeFlowSide.SALES,
        None,
    ),
    DocumentType.PURCHASE_ORDER: (
        AccountingInterpretation.ORDER_RECORD,
        TradeFlowSide.PURCHASE,
        None,
    ),
    DocumentType.E_WAY_BILL: (
        AccountingInterpretation.TRANSPORT_COMPLIANCE_ATTACHMENT,
        TradeFlowSide.COMPLIANCE,
        None,
    ),
}


def _hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _fuzzy_score(a: str, b: str) -> float:
    return SequenceMatcher(None, a.strip().lower(), b.strip().lower()).ratio()


def configure_ingestion_channel(
    db: Session,
    *,
    ctx: TenantContext,
    payload: IngestionChannelConfigUpsert,
) -> IngestionChannelConfig:
    existing = db.scalar(
        select(IngestionChannelConfig).where(
            IngestionChannelConfig.organization_id == ctx.organization_id,
            IngestionChannelConfig.channel_type == payload.channel_type,
        )
    )
    secret_hash = _hash_secret(payload.webhook_secret) if payload.webhook_secret else None
    senders = [s.strip().lower() for s in payload.allowed_senders if s.strip()]
    validated_company_id = verify_company_in_org(
        db, organization_id=ctx.organization_id, company_id=payload.default_company_id
    )

    if existing is None:
        config = IngestionChannelConfig(
            organization_id=ctx.organization_id,
            channel_type=payload.channel_type,
            is_enabled=payload.is_enabled,
            inbox_address=payload.inbox_address.strip().lower() if payload.inbox_address else None,
            whatsapp_phone_number_id=payload.whatsapp_phone_number_id,
            webhook_secret_hash=secret_hash,
            allowed_senders=senders,
            default_company_id=validated_company_id,
            default_tally_connection_id=payload.default_tally_connection_id,
        )
        db.add(config)
    else:
        config = existing
        config.is_enabled = payload.is_enabled
        if payload.inbox_address is not None:
            config.inbox_address = payload.inbox_address.strip().lower() or None
        if payload.whatsapp_phone_number_id is not None:
            config.whatsapp_phone_number_id = payload.whatsapp_phone_number_id or None
        if secret_hash is not None:
            config.webhook_secret_hash = secret_hash
        config.allowed_senders = senders
        config.default_company_id = validated_company_id
        config.default_tally_connection_id = payload.default_tally_connection_id

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="ingestion_channel.configured",
        resource_type="ingestion_channel",
        resource_id=payload.channel_type.value,
        after_state={"is_enabled": config.is_enabled, "allowed_senders": senders},
    )
    db.commit()
    db.refresh(config)
    return config


def _verify_channel_and_sender(
    db: Session,
    *,
    organization_id: uuid.UUID,
    channel_type: IngestionChannelType,
    sender: str,
    provided_secret: str | None,
) -> IngestionChannelConfig:
    config = db.scalar(
        select(IngestionChannelConfig).where(
            IngestionChannelConfig.organization_id == organization_id,
            IngestionChannelConfig.channel_type == channel_type,
        )
    )
    if config is None or not config.is_enabled:
        raise ForbiddenError(
            f"Ingestion channel '{channel_type.value}' is not enabled for this organization."
        )
    if config.webhook_secret_hash and (
        not provided_secret
        or not hmac.compare_digest(_hash_secret(provided_secret), config.webhook_secret_hash)
    ):
        raise ForbiddenError("Invalid ingestion webhook secret.")
    if config.allowed_senders and sender.strip().lower() not in config.allowed_senders:
        raise ForbiddenError(f"Sender '{sender}' is not authorized for {channel_type.value}.")
    return config


def _resolve_tally_connection(
    db: Session,
    *,
    organization_id: uuid.UUID,
    requested_conn_id: uuid.UUID | None,
) -> TallyConnection | None:
    if requested_conn_id is not None:
        return tally_service.get_connection_for_org(
            db, organization_id=organization_id, connection_id=requested_conn_id
        )
    return db.scalar(
        select(TallyConnection)
        .where(
            TallyConnection.organization_id == organization_id,
            TallyConnection.is_active.is_(True),
        )
        .order_by(TallyConnection.created_at.asc())
    )


def _match_party_ledger(
    *,
    party_name: str | None,
    party_gstin: str | None,
    ledgers: list[TallyMasterRecord],
) -> tuple[str | None, float, str]:
    if party_gstin:
        cleaned_gstin = party_gstin.strip().upper()
        for ledger in ledgers:
            if ledger.gstin and ledger.gstin.strip().upper() == cleaned_gstin:
                return ledger.name, 1.0, "matched"

    if party_name:
        target = party_name.strip().lower()
        for ledger in ledgers:
            if ledger.name.strip().lower() == target:
                return ledger.name, 0.98, "matched"

        best_name: str | None = None
        best_score = 0.0
        for ledger in ledgers:
            score = _fuzzy_score(target, ledger.name)
            if score > best_score:
                best_score = score
                best_name = ledger.name
        if best_name and best_score >= 0.78:
            return best_name, round(best_score, 3), "matched"

    return None, 0.0, "unknown_party"


def _check_party_gstin_mismatch(
    *,
    matched_party: str | None,
    party_gstin: str | None,
    ledgers: list[TallyMasterRecord],
) -> dict[str, str] | None:
    if not matched_party or not party_gstin:
        return None
    cleaned_doc_gstin = party_gstin.strip().upper()
    if not cleaned_doc_gstin:
        return None
    for ledger in ledgers:
        if ledger.name.strip().lower() == matched_party.strip().lower():
            if ledger.gstin and ledger.gstin.strip().upper() != cleaned_doc_gstin:
                return {
                    "code": "PARTY_GSTIN_MISMATCH",
                    "message": (
                        f"Extracted counterparty GSTIN ({cleaned_doc_gstin}) does not match "
                        f"Tally ledger '{matched_party}' GSTIN ({ledger.gstin.strip().upper()})."
                    ),
                }
            break
    return None


def _match_stock_items(
    *,
    line_items: list[dict[str, Any]],
    stock_masters: list[TallyMasterRecord],
) -> list[dict[str, Any]]:
    matched: list[dict[str, Any]] = []
    for item in line_items:
        desc = str(item.get("description") or "").strip()
        best_stock: str | None = None
        best_score = 0.0
        for st in stock_masters:
            score = 1.0 if st.name.strip().lower() == desc.lower() else _fuzzy_score(desc, st.name)
            if score > best_score:
                best_score = score
                best_stock = st.name
        matched.append(
            {
                "description": desc,
                "hsn_sac": item.get("hsn_sac"),
                "quantity": item.get("quantity"),
                "unit_price": item.get("unit_price"),
                "taxable_amount": item.get("taxable_amount"),
                "matched_stock_item": best_stock if best_score >= 0.72 else None,
                "match_confidence": round(best_score, 3) if best_score >= 0.72 else 0.0,
            }
        )
    return matched


def _suggest_ledgers(
    *,
    doc_type: DocumentType,
    cgst: Decimal,
    sgst: Decimal,
    igst: Decimal,
    ledgers: list[TallyMasterRecord],
) -> tuple[str | None, dict[str, str], str, list[dict[str, str]]]:
    ledger_names = {item.name.lower(): item.name for item in ledgers}
    warnings: list[dict[str, str]] = []

    base_candidates_map = {
        DocumentType.SALES_INVOICE: ["sales account", "sales", "local sales"],
        DocumentType.PURCHASE_INVOICE: ["purchase account", "purchases", "local purchases"],
        DocumentType.CREDIT_NOTE: ["sales return", "sales account", "sales"],
        DocumentType.DEBIT_NOTE: ["purchase return", "purchase account", "purchases"],
    }
    base_ledger: str | None = None
    for cand in base_candidates_map.get(doc_type, []):
        if cand in ledger_names:
            base_ledger = ledger_names[cand]
            break
    if base_ledger is None:
        parent_hint = (
            "sales"
            if doc_type in (DocumentType.SALES_INVOICE, DocumentType.CREDIT_NOTE)
            else "purchase"
        )
        for item in ledgers:
            if item.parent_name and parent_hint in item.parent_name.lower():
                base_ledger = item.name
                break

    if base_ledger is None:
        warnings.append(
            {
                "code": "UNKNOWN_BASE_LEDGER",
                "message": f"No matching base ledger found in Tally masters for {doc_type.value}.",
            }
        )

    is_sales_side = doc_type in (DocumentType.SALES_INVOICE, DocumentType.CREDIT_NOTE)
    tax_ledgers: dict[str, str] = {}
    tax_checks: list[tuple[str, Decimal, list[str]]] = [
        (
            "cgst",
            cgst,
            ["output cgst", "cgst output"] if is_sales_side else ["input cgst", "cgst input"],
        ),
        (
            "sgst",
            sgst,
            ["output sgst", "sgst output"] if is_sales_side else ["input sgst", "sgst input"],
        ),
        (
            "igst",
            igst,
            ["output igst", "igst output"] if is_sales_side else ["input igst", "igst input"],
        ),
    ]
    missing_tax = False
    for tax_key, tax_amt, candidates in tax_checks:
        if tax_amt <= Decimal("0.00"):
            continue
        found_tax: str | None = None
        for cand in candidates:
            if cand in ledger_names:
                found_tax = ledger_names[cand]
                break
        if found_tax:
            tax_ledgers[tax_key] = found_tax
        else:
            missing_tax = True
            warnings.append(
                {
                    "code": "UNKNOWN_TAX_LEDGER",
                    "message": f"Missing Tally ledger for {tax_key.upper()} ({tax_amt}).",
                }
            )

    mapping_status = "mapped" if (base_ledger and not missing_tax) else "unknown_ledger"
    return base_ledger, tax_ledgers, mapping_status, warnings


def _ensure_trade_workflow_definition(db: Session, *, ctx: TenantContext) -> WorkflowDefinition:
    existing = db.scalar(
        select(WorkflowDefinition).where(
            WorkflowDefinition.organization_id == ctx.organization_id,
            WorkflowDefinition.code == "sales-purchase-approval",
        )
    )
    if existing is not None:
        return existing

    return wf_service.create_workflow_definition(
        db,
        ctx=ctx,
        payload=WorkflowDefinitionCreate(
            name="Sales & Purchase Approval",
            code="sales-purchase-approval",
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
                    task_name="Queue Approved Voucher for Tally Prime",
                    task_type="tally_post",
                    sequence_order=2,
                    max_retries=1,
                    timeout_seconds=30,
                ),
            ],
        ),
    )


def _build_voucher_entries(
    *,
    voucher_type: TallyVoucherType,
    party_ledger: str,
    base_ledger: str,
    tax_ledgers: dict[str, str],
    taxable: Decimal,
    cgst: Decimal,
    sgst: Decimal,
    igst: Decimal,
    total: Decimal,
) -> list[TallyVoucherEntryInput]:
    # Debit party on Sales & Debit Note; Credit party on Purchase & Credit Note
    party_is_debit = voucher_type in (TallyVoucherType.SALES, TallyVoucherType.DEBIT_NOTE)
    counter_is_debit = not party_is_debit

    entries: list[TallyVoucherEntryInput] = [
        TallyVoucherEntryInput(ledger_name=party_ledger, amount=total, is_debit=party_is_debit),
        TallyVoucherEntryInput(ledger_name=base_ledger, amount=taxable, is_debit=counter_is_debit),
    ]
    for tax_key, amt in (("cgst", cgst), ("sgst", sgst), ("igst", igst)):
        if amt > Decimal("0.00") and tax_key in tax_ledgers:
            entries.append(
                TallyVoucherEntryInput(
                    ledger_name=tax_ledgers[tax_key],
                    amount=amt,
                    is_debit=counter_is_debit,
                )
            )
    return entries


def _create_voucher_and_workflow_for_transaction(
    db: Session,
    *,
    ctx: TenantContext,
    tx: TradeTransaction,
    doc: DocumentRecord,
    conn: TallyConnection,
    voucher_type: TallyVoucherType,
    assigned_reviewer_id: uuid.UUID | None = None,
    assigned_checker_id: uuid.UUID | None = None,
) -> TradeTransaction:
    assert tx.matched_party_ledger is not None
    assert tx.suggested_base_ledger is not None

    extracted = doc.extracted_data or {}
    ext_ref = tx.document_number or f"DOC-{str(doc.id)[:8]}"
    entries = _build_voucher_entries(
        voucher_type=voucher_type,
        party_ledger=tx.matched_party_ledger,
        base_ledger=tx.suggested_base_ledger,
        tax_ledgers=tx.suggested_tax_ledgers,
        taxable=tx.taxable_amount,
        cgst=tx.cgst_amount,
        sgst=tx.sgst_amount,
        igst=tx.igst_amount,
        total=tx.total_amount,
    )
    gst_applicable = (tx.cgst_amount + tx.sgst_amount + tx.igst_amount) > Decimal("0.00")
    place_of_supply = None
    if gst_applicable:
        place_of_supply = (
            state_name_from_gstin(tx.party_gstin)
            or str(extracted.get("billing_address") or "Maharashtra")[:64]
        )

    voucher = tally_service.create_draft_voucher(
        db,
        ctx=ctx,
        payload=TallyVoucherDraftCreate(
            connection_id=conn.id,
            company_id=conn.company_id,
            voucher_type=voucher_type,
            external_reference=ext_ref,
            voucher_date=tx.document_date or date.today(),
            party_ledger_name=tx.matched_party_ledger,
            narration=f"{tx.original_document_type.value} ({ext_ref})",
            total_amount=tx.total_amount,
            gst_applicable=gst_applicable,
            party_gstin=tx.party_gstin,
            place_of_supply=place_of_supply,
            cgst_amount=tx.cgst_amount,
            sgst_amount=tx.sgst_amount,
            igst_amount=tx.igst_amount,
            entries=entries,
            request_approval=False,
        ),
    )

    defn = _ensure_trade_workflow_definition(db, ctx=ctx)
    wf = wf_service.create_workflow_instance(
        db,
        ctx=ctx,
        payload=WorkflowInstanceCreate(
            definition_id=defn.id,
            company_id=conn.company_id,
            resource_type="tally_voucher",
            resource_id=voucher.id,
            title=f"{voucher_type.value}: {ext_ref} ({tx.matched_party_ledger})",
            amount=tx.total_amount,
            assigned_reviewer_id=assigned_reviewer_id,
            assigned_checker_id=assigned_checker_id,
            payload={
                "tally_voucher_id": str(voucher.id),
                "trade_transaction_id": str(tx.id),
                "original_document_type": tx.original_document_type.value,
            },
            submit_immediately=True,
        ),
    )

    # Bind the workflow's ApprovalRequest to TallyVoucher so Tally enforces exact workflow approval
    voucher.approval_request_id = wf.approval_request_id
    voucher.posting_status = TallyVoucherPostingStatus.PENDING_APPROVAL

    tx.tally_voucher_id = voucher.id
    tx.workflow_instance_id = wf.id
    tx.status = TradeTransactionStatus.PENDING_REVIEWER
    db.commit()
    db.refresh(tx)
    return tx


def process_trade_document(
    db: Session,
    *,
    ctx: TenantContext,
    filename: str,
    content_type: str,
    file_bytes: bytes,
    channel: IngestionChannelType = IngestionChannelType.UPLOAD,
    tally_connection_id: uuid.UUID | None = None,
    company_id: uuid.UUID | None = None,
    assigned_reviewer_id: uuid.UUID | None = None,
    assigned_checker_id: uuid.UUID | None = None,
    ocr_engine: OCREngine | None = None,
    llm_extractor: LLMExtractor | None = None,
    settings: Settings | None = None,
) -> TradeTransaction:
    """Ingest, classify, match against Tally, and route sales/purchase/order/e-way docs."""
    doc = doc_service.ingest_and_process_document(
        db,
        ctx=ctx,
        filename=filename,
        content_type=content_type,
        file_bytes=file_bytes,
        company_id=company_id,
        ocr_engine=ocr_engine,
        llm_extractor=llm_extractor,
        settings=settings,
    )
    return route_document_to_trade_automation(
        db,
        ctx=ctx,
        doc=doc,
        channel=channel,
        tally_connection_id=tally_connection_id,
        assigned_reviewer_id=assigned_reviewer_id,
        assigned_checker_id=assigned_checker_id,
    )


def route_existing_document_to_trade_automation(
    db: Session,
    *,
    ctx: TenantContext,
    document_id: uuid.UUID,
    tally_connection_id: uuid.UUID | None = None,
    assigned_reviewer_id: uuid.UUID | None = None,
    assigned_checker_id: uuid.UUID | None = None,
) -> TradeTransaction:
    """Route an existing DocumentRecord into Sales/Purchase Tally automation idempotently."""
    doc = doc_service.get_document_for_org(
        db, organization_id=ctx.organization_id, document_id=document_id
    )
    existing = db.scalar(
        select(TradeTransaction).where(
            TradeTransaction.organization_id == ctx.organization_id,
            TradeTransaction.source_document_id == doc.id,
        )
    )
    if existing is not None:
        return existing
    return route_document_to_trade_automation(
        db,
        ctx=ctx,
        doc=doc,
        channel=IngestionChannelType.UPLOAD,
        tally_connection_id=tally_connection_id,
        assigned_reviewer_id=assigned_reviewer_id,
        assigned_checker_id=assigned_checker_id,
    )


def route_document_to_trade_automation(
    db: Session,
    *,
    ctx: TenantContext,
    doc: doc_service.DocumentRecord,
    channel: IngestionChannelType = IngestionChannelType.UPLOAD,
    tally_connection_id: uuid.UUID | None = None,
    assigned_reviewer_id: uuid.UUID | None = None,
    assigned_checker_id: uuid.UUID | None = None,
) -> TradeTransaction:
    """Match an extracted DocumentRecord against Tally masters and create automation workflow."""
    if doc.document_type not in DOCUMENT_INTERPRETATION_MAP:
        raise AppError(
            message=(
                f"Document classified as '{doc.document_type.value}', which is not a "
                "supported sales/purchase/compliance document type."
            ),
            code="UNSUPPORTED_TRADE_DOCUMENT_TYPE",
            status_code=422,
        )

    extracted = doc.extracted_data or {}
    totals = doc.computed_totals or {}

    # Re-check sales vs purchase direction against tenant own GSTINs before routing
    supplier = extracted.get("supplier") or {}
    customer = extracted.get("customer") or {}
    own_gstins = doc_service.resolve_tenant_own_gstins(
        db, organization_id=ctx.organization_id, company_id=doc.company_id
    )
    if own_gstins and doc.document_type in (
        DocumentType.SALES_INVOICE,
        DocumentType.PURCHASE_INVOICE,
    ):
        own_set = set(own_gstins)
        sup_gstin = str(supplier.get("gstin") or "").strip().upper()
        cust_gstin = str(customer.get("gstin") or "").strip().upper()
        if sup_gstin in own_set and cust_gstin not in own_set:
            doc.document_type = DocumentType.SALES_INVOICE
        elif cust_gstin in own_set and sup_gstin not in own_set:
            doc.document_type = DocumentType.PURCHASE_INVOICE

    interpretation, flow_side, voucher_type = DOCUMENT_INTERPRETATION_MAP[doc.document_type]
    conn = _resolve_tally_connection(
        db, organization_id=ctx.organization_id, requested_conn_id=tally_connection_id
    )

    # Identify accounting party based on sales vs purchase side
    if flow_side == TradeFlowSide.SALES:
        party_name = customer.get("name") or supplier.get("name")
        party_gstin = customer.get("gstin") or extracted.get("gstin")
    else:
        party_name = supplier.get("name") or customer.get("name")
        party_gstin = supplier.get("gstin") or extracted.get("gstin")

    ledgers: list[TallyMasterRecord] = []
    stock_masters: list[TallyMasterRecord] = []
    if conn is not None:
        masters = db.scalars(
            select(TallyMasterRecord).where(
                TallyMasterRecord.organization_id == ctx.organization_id,
                TallyMasterRecord.connection_id == conn.id,
            )
        ).all()
        ledgers = [m for m in masters if m.master_type == "ledger"]
        stock_masters = [m for m in masters if m.master_type == "stock_item"]

    matched_party, party_conf, party_status = _match_party_ledger(
        party_name=party_name,
        party_gstin=party_gstin,
        ledgers=ledgers,
    )
    matched_items = _match_stock_items(
        line_items=extracted.get("line_items") or [],
        stock_masters=stock_masters,
    )

    taxable = round_money(totals.get("line_taxable_sum") or extracted.get("taxable_amount") or "0")
    cgst = round_money(totals.get("cgst_amount") or "0")
    sgst = round_money(totals.get("sgst_amount") or "0")
    igst = round_money(totals.get("igst_amount") or "0")
    total = round_money(extracted.get("total_amount") or totals.get("computed_total") or "0")

    warnings: list[dict[str, Any]] = list(doc.validation_errors)
    gstin_mismatch = _check_party_gstin_mismatch(
        matched_party=matched_party,
        party_gstin=party_gstin,
        ledgers=ledgers,
    )
    if gstin_mismatch is not None:
        warnings.append(gstin_mismatch)
    if (
        party_status == "unknown_party"
        and interpretation != AccountingInterpretation.TRANSPORT_COMPLIANCE_ATTACHMENT
    ):
        warnings.append(
            {
                "code": "UNKNOWN_PARTY_LEDGER",
                "message": (
                    f"Counterparty '{party_name or 'unknown'}' "
                    "could not be matched to a Tally ledger."
                ),
            }
        )

    base_ledger: str | None = None
    tax_ledgers: dict[str, str] = {}
    mapping_status = "not_applicable"
    if interpretation == AccountingInterpretation.LEDGER_VOUCHER:
        base_ledger, tax_ledgers, mapping_status, ledger_warnings = _suggest_ledgers(
            doc_type=doc.document_type,
            cgst=cgst,
            sgst=sgst,
            igst=igst,
            ledgers=ledgers,
        )
        warnings.extend(ledger_warnings)

    raw_doc_date = extracted.get("document_date")
    doc_date = date.fromisoformat(raw_doc_date) if raw_doc_date else None
    due_date = date.fromisoformat(extracted["due_date"]) if extracted.get("due_date") else None

    tx = TradeTransaction(
        organization_id=ctx.organization_id,
        source_document_id=doc.id,
        original_document_type=doc.document_type,
        accounting_interpretation=interpretation,
        flow_side=flow_side,
        channel=channel,
        document_number=extracted.get("document_number"),
        document_date=doc_date,
        due_date=due_date,
        party_name=party_name,
        party_gstin=party_gstin,
        matched_party_ledger=matched_party,
        party_match_confidence=party_conf,
        party_match_status=party_status,
        suggested_base_ledger=base_ledger,
        suggested_tax_ledgers=tax_ledgers,
        ledger_mapping_status=mapping_status,
        matched_stock_items=matched_items,
        taxable_amount=taxable,
        cgst_amount=cgst,
        sgst_amount=sgst,
        igst_amount=igst,
        total_amount=total,
        tally_connection_id=conn.id if conn else None,
        status=TradeTransactionStatus.INGESTED,
        validation_warnings=warnings,
    )
    db.add(tx)
    db.flush()

    # Branch 1: Non-posting Order Records (Purchase Order / Sales Order)
    if interpretation == AccountingInterpretation.ORDER_RECORD:
        order = TradeOrderRecord(
            organization_id=ctx.organization_id,
            source_document_id=doc.id,
            order_type=doc.document_type.value,
            order_number=tx.document_number,
            order_date=tx.document_date,
            due_date=tx.due_date,
            party_name=tx.party_name,
            party_gstin=tx.party_gstin,
            matched_party_ledger=tx.matched_party_ledger,
            line_items=matched_items,
            total_amount=tx.total_amount,
            status="open",
        )
        db.add(order)
        db.flush()
        tx.linked_order_id = order.id
        tx.status = TradeTransactionStatus.ORDER_RECORDED
        db.commit()
        db.refresh(tx)
        return tx

    # Branch 2: E-Way Bill transport compliance attachment
    if interpretation == AccountingInterpretation.TRANSPORT_COMPLIANCE_ATTACHMENT:
        raw_text = doc.extracted_text or ""
        transporter_m = re.search(r"Transporter\s*ID\s*[:#-]\s*([A-Z0-9]{10,20})", raw_text, re.I)
        vehicle_m = re.search(r"Vehicle\s*No\s*[:#-]\s*([A-Z0-9-]{6,20})", raw_text, re.I)
        inv_ref_m = re.search(
            r"(?:Linked\s*Invoice|Invoice\s*Ref|Ref\s*Invoice)\s*[:#-]\s*([A-Z0-9/_-]{3,40})",
            raw_text,
            re.I,
        )
        linked_inv_no = inv_ref_m.group(1).strip() if inv_ref_m else None
        linked_tx: TradeTransaction | None = None
        if linked_inv_no:
            linked_tx = db.scalar(
                select(TradeTransaction).where(
                    TradeTransaction.organization_id == ctx.organization_id,
                    TradeTransaction.document_number == linked_inv_no,
                    TradeTransaction.accounting_interpretation
                    != AccountingInterpretation.TRANSPORT_COMPLIANCE_ATTACHMENT,
                )
            )
        ewb = EWayBillRecord(
            organization_id=ctx.organization_id,
            source_document_id=doc.id,
            trade_transaction_id=tx.id,
            ewb_number=tx.document_number,
            ewb_date=tx.document_date,
            transporter_id=transporter_m.group(1).strip() if transporter_m else None,
            vehicle_no=vehicle_m.group(1).strip() if vehicle_m else None,
            linked_invoice_number=linked_inv_no,
            linked_trade_transaction_id=linked_tx.id if linked_tx else None,
            link_status="linked" if linked_tx else "unlinked",
        )
        db.add(ewb)
        tx.status = TradeTransactionStatus.EWAY_LINKED
        db.commit()
        db.refresh(tx)
        return tx

    # Branch 3: Ledger Voucher documents (Sales/Purchase Invoice, Debit/Credit Note)
    blocking_doc_errors = [err for err in doc.validation_errors if err.get("severity") == "error"]
    if (
        conn is None
        or party_status != "matched"
        or mapping_status != "mapped"
        or blocking_doc_errors
        or voucher_type is None
    ):
        tx.status = TradeTransactionStatus.NEEDS_MAPPING
        db.commit()
        db.refresh(tx)
        return tx

    return _create_voucher_and_workflow_for_transaction(
        db,
        ctx=ctx,
        tx=tx,
        doc=doc,
        conn=conn,
        voucher_type=voucher_type,
        assigned_reviewer_id=assigned_reviewer_id,
        assigned_checker_id=assigned_checker_id,
    )


def ingest_from_email(
    db: Session,
    *,
    ctx: TenantContext,
    payload: EmailIngestionPayload,
    provided_secret: str | None,
    ocr_engine: OCREngine | None = None,
    llm_extractor: LLMExtractor | None = None,
    settings: Settings | None = None,
) -> TradeTransaction:
    config = _verify_channel_and_sender(
        db,
        organization_id=ctx.organization_id,
        channel_type=IngestionChannelType.EMAIL,
        sender=payload.sender_email,
        provided_secret=provided_secret,
    )
    file_bytes = base64.b64decode(payload.attachment_base64)
    return process_trade_document(
        db,
        ctx=ctx,
        filename=payload.filename,
        content_type=payload.content_type,
        file_bytes=file_bytes,
        channel=IngestionChannelType.EMAIL,
        tally_connection_id=payload.tally_connection_id or config.default_tally_connection_id,
        company_id=payload.company_id or config.default_company_id,
        ocr_engine=ocr_engine,
        llm_extractor=llm_extractor,
        settings=settings,
    )


def ingest_from_whatsapp(
    db: Session,
    *,
    ctx: TenantContext,
    payload: WhatsAppIngestionPayload,
    provided_secret: str | None,
    ocr_engine: OCREngine | None = None,
    llm_extractor: LLMExtractor | None = None,
    settings: Settings | None = None,
) -> TradeTransaction:
    config = _verify_channel_and_sender(
        db,
        organization_id=ctx.organization_id,
        channel_type=IngestionChannelType.WHATSAPP_BUSINESS,
        sender=payload.from_phone,
        provided_secret=provided_secret,
    )
    file_bytes = base64.b64decode(payload.media_base64)
    return process_trade_document(
        db,
        ctx=ctx,
        filename=payload.filename,
        content_type=payload.content_type,
        file_bytes=file_bytes,
        channel=IngestionChannelType.WHATSAPP_BUSINESS,
        tally_connection_id=payload.tally_connection_id or config.default_tally_connection_id,
        company_id=payload.company_id or config.default_company_id,
        ocr_engine=ocr_engine,
        llm_extractor=llm_extractor,
        settings=settings,
    )


def update_mapping_and_route(
    db: Session,
    *,
    ctx: TenantContext,
    transaction_id: uuid.UUID,
    payload: TradeMappingUpdateRequest,
) -> TradeTransaction:
    tx = db.scalar(
        select(TradeTransaction).where(
            TradeTransaction.id == transaction_id,
            TradeTransaction.organization_id == ctx.organization_id,
        )
    )
    if tx is None:
        raise NotFoundError("Trade transaction not found in this organization.")

    if tx.accounting_interpretation != AccountingInterpretation.LEDGER_VOUCHER:
        raise AppError("Mapping applies only to ledger-voucher transactions.", status_code=400)

    conn = _resolve_tally_connection(
        db, organization_id=ctx.organization_id, requested_conn_id=tx.tally_connection_id
    )
    if conn is None:
        raise NotFoundError("No active Tally connection found for organization.")

    ledgers = {
        m.name
        for m in db.scalars(
            select(TallyMasterRecord).where(
                TallyMasterRecord.organization_id == ctx.organization_id,
                TallyMasterRecord.connection_id == conn.id,
                TallyMasterRecord.master_type == "ledger",
            )
        ).all()
    }
    required = {payload.matched_party_ledger, payload.suggested_base_ledger}
    required.update(payload.suggested_tax_ledgers.values())
    missing = sorted(required - ledgers)
    if missing:
        raise AppError(
            message=(
                f"Selected ledger(s) do not exist in synced Tally masters: {', '.join(missing)}."
            ),
            code="UNKNOWN_TALLY_LEDGER",
            status_code=422,
        )

    doc = doc_service.get_document_for_org(
        db, organization_id=ctx.organization_id, document_id=tx.source_document_id
    )
    _, _, voucher_type = DOCUMENT_INTERPRETATION_MAP[tx.original_document_type]
    assert voucher_type is not None

    tx.matched_party_ledger = payload.matched_party_ledger
    tx.party_match_status = "matched"
    tx.party_match_confidence = 1.0
    tx.suggested_base_ledger = payload.suggested_base_ledger
    tx.suggested_tax_ledgers = payload.suggested_tax_ledgers
    tx.ledger_mapping_status = "mapped"
    tx.tally_connection_id = conn.id
    resolved_codes = ("UNKNOWN_PARTY_LEDGER", "UNKNOWN_BASE_LEDGER", "UNKNOWN_TAX_LEDGER")
    tx.validation_warnings = [
        w for w in tx.validation_warnings if w.get("code") not in resolved_codes
    ]

    return _create_voucher_and_workflow_for_transaction(
        db,
        ctx=ctx,
        tx=tx,
        doc=doc,
        conn=conn,
        voucher_type=voucher_type,
        assigned_reviewer_id=payload.assigned_reviewer_id,
        assigned_checker_id=payload.assigned_checker_id,
    )


def _build_default_missing_ledger_specs(tx: TradeTransaction) -> list[dict[str, Any]]:
    """Derive default Tally master ledger definitions from unresolved transaction warnings."""
    is_sales_side = tx.original_document_type in (
        DocumentType.SALES_INVOICE,
        DocumentType.CREDIT_NOTE,
    )
    specs: list[dict[str, Any]] = []

    if tx.party_match_status != "matched" or not tx.matched_party_ledger:
        party_name = (tx.party_name or "").strip()
        if not party_name or party_name.lower() == "unknown":
            party_name = f"Party {str(tx.document_number or tx.id)[:24]}"
        specs.append(
            {
                "name": party_name,
                "parent_name": "Sundry Debtors" if is_sales_side else "Sundry Creditors",
                "gstin": tx.party_gstin,
                "tax_duty_head": None,
            }
        )

    if not tx.suggested_base_ledger:
        base_map = {
            DocumentType.SALES_INVOICE: ("Sales Account", "Sales Accounts"),
            DocumentType.PURCHASE_INVOICE: ("Purchase Account", "Purchase Accounts"),
            DocumentType.CREDIT_NOTE: ("Sales Return", "Sales Accounts"),
            DocumentType.DEBIT_NOTE: ("Purchase Return", "Purchase Accounts"),
        }
        base_name, base_parent = base_map.get(
            tx.original_document_type, ("Sales Account", "Sales Accounts")
        )
        specs.append({"name": base_name, "parent_name": base_parent, "tax_duty_head": None})

    tax_defs: list[tuple[str, Decimal, str, str, str]] = [
        (
            "cgst",
            tx.cgst_amount,
            "Output CGST" if is_sales_side else "Input CGST",
            "Duties & Taxes",
            "Central Tax",
        ),
        (
            "sgst",
            tx.sgst_amount,
            "Output SGST" if is_sales_side else "Input SGST",
            "Duties & Taxes",
            "State Tax",
        ),
        (
            "igst",
            tx.igst_amount,
            "Output IGST" if is_sales_side else "Input IGST",
            "Duties & Taxes",
            "Integrated Tax",
        ),
    ]
    existing_taxes = tx.suggested_tax_ledgers or {}
    for key, amt, default_name, parent_name, duty_head in tax_defs:
        if amt > Decimal("0.00") and key not in existing_taxes:
            specs.append(
                {
                    "name": default_name,
                    "parent_name": parent_name,
                    "tax_duty_head": duty_head,
                }
            )
    return specs


def _build_default_missing_stock_item_specs(tx: TradeTransaction) -> list[dict[str, Any]]:
    """Derive Tally Stock Item definitions for unmatched extracted invoice line items."""
    specs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in tx.matched_stock_items or []:
        if item.get("matched_stock_item"):
            continue
        desc = str(item.get("description") or "").strip()
        if not desc:
            continue
        # Preserve clean <= 120 char item names so fuzzy/exact matching clears after creation
        clean_name = desc[:120].strip()
        key = clean_name.lower()
        if key in seen:
            continue
        seen.add(key)
        specs.append(
            {
                "name": clean_name,
                "unit": str(item.get("unit") or "Nos").strip() or "Nos",
                "hsn_sac": str(item.get("hsn_sac") or "").strip() or None,
            }
        )
    return specs


def create_missing_ledgers_for_transaction(
    db: Session,
    *,
    ctx: TenantContext,
    transaction_id: uuid.UUID,
    payload: CreateMissingLedgersRequest,
    idempotency_key: str | None = None,
) -> TradeTransaction:
    """Queue Tally All Masters creation for missing ledgers and/or unmatched stock items."""
    tx = db.scalar(
        select(TradeTransaction).where(
            TradeTransaction.id == transaction_id,
            TradeTransaction.organization_id == ctx.organization_id,
        )
    )
    if tx is None:
        raise NotFoundError("Trade transaction not found in this organization.")
    if tx.accounting_interpretation != AccountingInterpretation.LEDGER_VOUCHER:
        raise ConflictError("Missing-master creation applies only to ledger-voucher transactions.")
    if tx.status == TradeTransactionStatus.POSTED:
        raise ConflictError("Transaction is already posted to Tally.")

    conn = _resolve_tally_connection(
        db,
        organization_id=ctx.organization_id,
        requested_conn_id=payload.tally_connection_id or tx.tally_connection_id,
    )
    if conn is None:
        raise NotFoundError("No active Tally connection found for organization.")

    ledgers = (
        [item.model_dump() for item in payload.ledgers]
        if payload.ledgers is not None
        else _build_default_missing_ledger_specs(tx)
    )
    stock_items = (
        [item.model_dump() for item in payload.stock_items]
        if payload.stock_items is not None
        else _build_default_missing_stock_item_specs(tx)
    )
    if not ledgers and not stock_items:
        return re_evaluate_trade_transaction_after_master_sync(
            db,
            organization_id=ctx.organization_id,
            transaction_id=tx.id,
            actor_user_id=ctx.user_id,
            conn=conn,
        )

    job = tally_service.queue_ledger_creation_job(
        db,
        ctx=ctx,
        connection_id=conn.id,
        ledgers=ledgers,
        stock_items=stock_items,
        transaction_id=tx.id,
        idempotency_key=idempotency_key,
    )
    tx.tally_connection_id = conn.id
    tx.posting_result = {
        "status": "creating_ledgers",
        "job_id": str(job.id),
        "ledgers": [item["name"] for item in (job.request_payload or {}).get("ledgers", [])],
        "stock_items": [
            item["name"] for item in (job.request_payload or {}).get("stock_items", [])
        ],
    }
    db.commit()
    db.refresh(tx)
    return tx


def re_evaluate_trade_transaction_after_master_sync(
    db: Session,
    *,
    organization_id: uuid.UUID,
    transaction_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
    conn: TallyConnection | None = None,
) -> TradeTransaction:
    """Re-match party/base/tax ledgers after Tally masters update and create workflow if ready."""
    tx = db.scalar(
        select(TradeTransaction).where(
            TradeTransaction.id == transaction_id,
            TradeTransaction.organization_id == organization_id,
        )
    )
    if tx is None:
        raise NotFoundError("Trade transaction not found in this organization.")

    resolved_conn = conn or _resolve_tally_connection(
        db, organization_id=organization_id, requested_conn_id=tx.tally_connection_id
    )
    if resolved_conn is None:
        return tx

    masters = db.scalars(
        select(TallyMasterRecord).where(
            TallyMasterRecord.organization_id == organization_id,
            TallyMasterRecord.connection_id == resolved_conn.id,
        )
    ).all()
    ledgers = [m for m in masters if m.master_type == "ledger"]
    stock_masters = [m for m in masters if m.master_type == "stock_item"]

    doc = doc_service.get_document_for_org(
        db, organization_id=organization_id, document_id=tx.source_document_id
    )
    extracted = doc.extracted_data or {}

    matched_party, party_conf, party_status = _match_party_ledger(
        party_name=tx.party_name,
        party_gstin=tx.party_gstin,
        ledgers=ledgers,
    )
    matched_items = _match_stock_items(
        line_items=extracted.get("line_items") or [],
        stock_masters=stock_masters,
    )
    base_ledger, tax_ledgers, mapping_status, ledger_warnings = _suggest_ledgers(
        doc_type=tx.original_document_type,
        cgst=tx.cgst_amount,
        sgst=tx.sgst_amount,
        igst=tx.igst_amount,
        ledgers=ledgers,
    )

    ledger_codes = {
        "UNKNOWN_PARTY_LEDGER",
        "UNKNOWN_BASE_LEDGER",
        "UNKNOWN_TAX_LEDGER",
        "PARTY_GSTIN_MISMATCH",
    }
    kept_warnings = [w for w in tx.validation_warnings if w.get("code") not in ledger_codes]
    gstin_mismatch = _check_party_gstin_mismatch(
        matched_party=matched_party,
        party_gstin=tx.party_gstin,
        ledgers=ledgers,
    )
    if gstin_mismatch is not None:
        kept_warnings.append(gstin_mismatch)
    if party_status == "unknown_party":
        kept_warnings.append(
            {
                "code": "UNKNOWN_PARTY_LEDGER",
                "message": (
                    f"Counterparty '{tx.party_name or 'unknown'}' "
                    "could not be matched to a Tally ledger."
                ),
            }
        )
    kept_warnings.extend(ledger_warnings)

    tx.matched_party_ledger = matched_party
    tx.party_match_confidence = party_conf
    tx.party_match_status = party_status
    tx.suggested_base_ledger = base_ledger
    tx.suggested_tax_ledgers = tax_ledgers
    tx.ledger_mapping_status = mapping_status
    tx.matched_stock_items = matched_items
    tx.tally_connection_id = resolved_conn.id
    tx.validation_warnings = kept_warnings

    blocking_doc_errors = [err for err in doc.validation_errors if err.get("severity") == "error"]
    _, _, voucher_type = DOCUMENT_INTERPRETATION_MAP[tx.original_document_type]
    if (
        party_status == "matched"
        and mapping_status == "mapped"
        and not blocking_doc_errors
        and voucher_type is not None
        and tx.tally_voucher_id is None
    ):
        tx.posting_result = {"status": "ledgers_synced", "ready_for_review": True}
        synthetic_ctx = TenantContext(
            user_id=actor_user_id or resolved_conn.id,
            supabase_user_id=str(actor_user_id or resolved_conn.id),
            organization_id=organization_id,
            role=Role.ORGANIZATION_OWNER,
            permissions=ALL_PERMISSIONS,
        )
        return _create_voucher_and_workflow_for_transaction(
            db,
            ctx=synthetic_ctx,
            tx=tx,
            doc=doc,
            conn=resolved_conn,
            voucher_type=voucher_type,
        )

    if tx.tally_voucher_id is not None and (tx.posting_result or {}).get("status") == (
        "creating_ledgers"
    ):
        tx.posting_result = {"status": "masters_synced"}

    db.commit()
    db.refresh(tx)
    return tx


def reviewer_approve_transaction(
    db: Session,
    *,
    ctx: TenantContext,
    transaction_id: uuid.UUID,
    payload: TradeApprovalActionRequest,
) -> TradeTransaction:
    tx = db.scalar(
        select(TradeTransaction).where(
            TradeTransaction.id == transaction_id,
            TradeTransaction.organization_id == ctx.organization_id,
        )
    )
    if tx is None or tx.workflow_instance_id is None:
        raise NotFoundError("Workflow-backed trade transaction not found.")

    wf = wf_service.approve_workflow_stage(
        db,
        ctx=ctx,
        instance_id=tx.workflow_instance_id,
        payload=WorkflowDecisionRequest(comment=payload.comment),
    )
    tx.status = (
        TradeTransactionStatus.PENDING_CHECKER
        if wf.status == WorkflowStatus.CHECKER_APPROVAL
        else TradeTransactionStatus.APPROVED
    )
    db.commit()
    db.refresh(tx)
    return tx


def checker_approve_and_post_transaction(
    db: Session,
    *,
    ctx: TenantContext,
    transaction_id: uuid.UUID,
    payload: TradeApprovalActionRequest,
    idempotency_key: str,
) -> TradeTransaction:
    tx = db.scalar(
        select(TradeTransaction).where(
            TradeTransaction.id == transaction_id,
            TradeTransaction.organization_id == ctx.organization_id,
        )
    )
    if tx is None or tx.workflow_instance_id is None:
        raise NotFoundError("Workflow-backed trade transaction not found.")

    wf = wf_service.approve_workflow_stage(
        db,
        ctx=ctx,
        instance_id=tx.workflow_instance_id,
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
    tx.status = (
        TradeTransactionStatus.APPROVED
        if executed_wf.status == WorkflowStatus.COMPLETED
        else TradeTransactionStatus.FAILED
    )
    if executed_wf.status == WorkflowStatus.FAILED:
        tx.posting_result = {"status": "failed", "workflow_status": executed_wf.status.value}
    else:
        tx.posting_result = {
            "status": "queued_for_tally",
            "workflow_status": executed_wf.status.value,
        }
    db.commit()
    db.refresh(tx)
    return tx


def reject_transaction(
    db: Session,
    *,
    ctx: TenantContext,
    transaction_id: uuid.UUID,
    payload: TradeApprovalActionRequest,
) -> TradeTransaction:
    tx = db.scalar(
        select(TradeTransaction).where(
            TradeTransaction.id == transaction_id,
            TradeTransaction.organization_id == ctx.organization_id,
        )
    )
    if tx is None or tx.workflow_instance_id is None:
        raise NotFoundError("Workflow-backed trade transaction not found.")

    wf_service.reject_or_request_correction(
        db,
        ctx=ctx,
        instance_id=tx.workflow_instance_id,
        payload=WorkflowRejectRequest(
            reason=payload.reason or "Rejected during accounting review.",
            comment=payload.comment,
        ),
    )
    tx.status = TradeTransactionStatus.REJECTED
    db.commit()
    db.refresh(tx)
    return tx


def sync_transaction_posting_result(
    db: Session,
    *,
    ctx: TenantContext,
    transaction_id: uuid.UUID,
) -> TradeTransaction:
    tx = db.scalar(
        select(TradeTransaction).where(
            TradeTransaction.id == transaction_id,
            TradeTransaction.organization_id == ctx.organization_id,
        )
    )
    if tx is None:
        raise NotFoundError("Trade transaction not found.")
    if tx.tally_voucher_id is None:
        return tx

    voucher = db.scalar(
        select(TallyVoucher).where(
            TallyVoucher.id == tx.tally_voucher_id,
            TallyVoucher.organization_id == ctx.organization_id,
        )
    )
    if voucher is None:
        return tx

    if voucher.posting_status == TallyVoucherPostingStatus.POSTED:
        tx.status = TradeTransactionStatus.POSTED
        tx.posting_result = {
            "status": "posted",
            "tally_guid": voucher.tally_guid,
            "tally_master_id": voucher.tally_master_id,
            "posted_at": voucher.posted_at.isoformat() if voucher.posted_at else None,
        }
    elif voucher.posting_status == TallyVoucherPostingStatus.FAILED:
        tx.status = TradeTransactionStatus.FAILED
        latest_job = db.scalar(
            select(TallySyncJob)
            .where(
                TallySyncJob.voucher_id == voucher.id,
                TallySyncJob.organization_id == ctx.organization_id,
            )
            .order_by(TallySyncJob.created_at.desc())
        )
        tx.posting_result = {
            "status": "failed",
            "error": latest_job.error_message if latest_job else None,
        }

    db.commit()
    db.refresh(tx)
    return tx


def retry_failed_tally_post(
    db: Session,
    *,
    ctx: TenantContext,
    transaction_id: uuid.UUID,
    payload: RetryTallyPostRequest,
) -> TradeTransaction:
    """Re-queue an approved-but-failed Tally voucher (e.g. after updating EDU date or items)."""
    tx = db.scalar(
        select(TradeTransaction).where(
            TradeTransaction.id == transaction_id,
            TradeTransaction.organization_id == ctx.organization_id,
        )
    )
    if tx is None or tx.tally_voucher_id is None:
        raise NotFoundError("Voucher-backed trade transaction not found.")
    if tx.status == TradeTransactionStatus.POSTED:
        raise ConflictError("Transaction is already posted to Tally.")

    voucher = db.scalar(
        select(TallyVoucher).where(
            TallyVoucher.id == tx.tally_voucher_id,
            TallyVoucher.organization_id == ctx.organization_id,
        )
    )
    if voucher is None or voucher.approval_request_id is None:
        raise NotFoundError("Approved Tally voucher record not found.")

    if payload.voucher_date is not None:
        voucher.voucher_date = payload.voucher_date
        tx.document_date = payload.voucher_date
    clean_state = state_name_from_gstin(voucher.party_gstin)
    if clean_state:
        voucher.place_of_supply = clean_state
    voucher.posting_status = TallyVoucherPostingStatus.APPROVED
    db.flush()

    retry_key = f"retry-{tx.id}-{uuid.uuid4().hex[:12]}"
    tally_service.queue_approved_voucher_post(
        db,
        ctx=ctx,
        voucher_id=voucher.id,
        approval_request_id=voucher.approval_request_id,
        idempotency_key=retry_key,
    )
    tx.status = TradeTransactionStatus.APPROVED
    tx.posting_result = {"status": "queued_for_tally"}
    db.commit()
    db.refresh(tx)
    return tx


def serialize_trade_transaction(db: Session, *, tx: TradeTransaction) -> TradeTransactionResponse:
    resp = TradeTransactionResponse.model_validate(tx)
    if tx.linked_order_id:
        order = db.scalar(select(TradeOrderRecord).where(TradeOrderRecord.id == tx.linked_order_id))
        if order:
            resp.order_record = order  # type: ignore[assignment]
    ewb = db.scalar(select(EWayBillRecord).where(EWayBillRecord.trade_transaction_id == tx.id))
    if ewb:
        resp.eway_bill = ewb  # type: ignore[assignment]
    return resp
