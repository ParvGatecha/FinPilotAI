"""Unified organization-scoped dashboard metrics aggregation & dev/demo data seeder."""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import ForbiddenError
from app.core.financial import round_money
from app.core.security import Permission, Role, TenantContext
from app.modules.accounting.models import (
    IngestionChannelConfig,
    IngestionChannelType,
    TradeFlowSide,
    TradeOrderRecord,
    TradeTransaction,
    TradeTransactionStatus,
)
from app.modules.audit.models import AuditLog
from app.modules.audit.service import record_audit_log
from app.modules.documents.models import DocumentRecord, DocumentStatus, DocumentType
from app.modules.gst.models import (
    GstNoticeRecord,
    GstNoticeStatus,
    GstReconciliationRun,
    GstReviewStatus,
)
from app.modules.integrations.models import (
    TallyCommandType,
    TallyConnection,
    TallyConnectionStatus,
    TallyJobStatus,
    TallyMasterRecord,
    TallySyncJob,
    TallyVoucher,
    TallyVoucherPostingStatus,
    TallyVoucherType,
)
from app.modules.payroll.models import PayrollEmployee, PayrollRun, PayrollRunStatus
from app.modules.reconciliation.models import (
    AccountingReconciliationEntry,
    BankStatementImport,
    BankStatementTransaction,
)
from app.modules.reporting.models import AgingInvoiceRecord, AgingSide
from app.modules.tds.models import TdsMonthlySummary, TdsPaymentStatus
from app.modules.workflows.models import (
    WorkflowDefinition,
    WorkflowInstance,
    WorkflowStatus,
)
from app.modules.workflows.schemas import TaskTemplateItem


def build_unified_overview(
    db: Session,
    *,
    ctx: TenantContext,
    as_of_date: date | None = None,
) -> dict[str, Any]:
    """Compute real-time multi-module dashboard metrics strictly from persisted tenant records."""
    today = as_of_date or date.today()
    org_id = ctx.organization_id

    vouchers = list(
        db.scalars(select(TallyVoucher).where(TallyVoucher.organization_id == org_id)).all()
    )
    trade_txs = list(
        db.scalars(
            select(TradeTransaction).where(
                TradeTransaction.organization_id == org_id,
                TradeTransaction.tally_voucher_id.is_(None),
                TradeTransaction.status.in_(
                    [
                        TradeTransactionStatus.APPROVED,
                        TradeTransactionStatus.POSTED,
                    ]
                ),
            )
        ).all()
    )

    total_sales = Decimal("0.0000")
    sales_count = 0
    total_purchases = Decimal("0.0000")
    purchases_count = 0
    monthly_series: dict[str, dict[str, Decimal]] = defaultdict(
        lambda: {"sales": Decimal("0.0000"), "purchases": Decimal("0.0000")}
    )

    for v in vouchers:
        period = v.voucher_date.strftime("%Y-%m")
        amt = round_money(v.total_amount)
        if v.voucher_type == TallyVoucherType.SALES:
            total_sales = round_money(total_sales + amt)
            sales_count += 1
            monthly_series[period]["sales"] = round_money(monthly_series[period]["sales"] + amt)
        elif v.voucher_type == TallyVoucherType.CREDIT_NOTE:
            total_sales = round_money(total_sales - amt)
            monthly_series[period]["sales"] = round_money(monthly_series[period]["sales"] - amt)
        elif v.voucher_type == TallyVoucherType.PURCHASE:
            total_purchases = round_money(total_purchases + amt)
            purchases_count += 1
            monthly_series[period]["purchases"] = round_money(
                monthly_series[period]["purchases"] + amt
            )
        elif v.voucher_type == TallyVoucherType.DEBIT_NOTE:
            total_purchases = round_money(total_purchases - amt)
            monthly_series[period]["purchases"] = round_money(
                monthly_series[period]["purchases"] - amt
            )

    for tx in trade_txs:
        period = (tx.document_date or tx.created_at.date()).strftime("%Y-%m")
        amt = round_money(tx.total_amount)
        if tx.flow_side == TradeFlowSide.SALES:
            total_sales = round_money(total_sales + amt)
            sales_count += 1
            monthly_series[period]["sales"] = round_money(monthly_series[period]["sales"] + amt)
        elif tx.flow_side == TradeFlowSide.PURCHASE:
            total_purchases = round_money(total_purchases + amt)
            purchases_count += 1
            monthly_series[period]["purchases"] = round_money(
                monthly_series[period]["purchases"] + amt
            )

    # AR / AP Totals
    aging_rows = list(
        db.scalars(
            select(AgingInvoiceRecord).where(AgingInvoiceRecord.organization_id == org_id)
        ).all()
    )
    open_ar = [a for a in aging_rows if a.side == AgingSide.RECEIVABLE and a.outstanding_amount > 0]
    open_ap = [a for a in aging_rows if a.side == AgingSide.PAYABLE and a.outstanding_amount > 0]
    total_receivables = round_money(sum((a.outstanding_amount for a in open_ar), Decimal("0")))
    overdue_receivables = round_money(
        sum((a.outstanding_amount for a in open_ar if a.due_date < today), Decimal("0"))
    )
    total_payables = round_money(sum((a.outstanding_amount for a in open_ap), Decimal("0")))
    overdue_payables = round_money(
        sum((a.outstanding_amount for a in open_ap if a.due_date < today), Decimal("0"))
    )

    # Pending Approvals across Workflows, GST Notices, TDS Monthly, & Payroll
    pending_workflows = list(
        db.scalars(
            select(WorkflowInstance)
            .where(
                WorkflowInstance.organization_id == org_id,
                WorkflowInstance.status.in_(
                    [
                        WorkflowStatus.SUBMITTED,
                        WorkflowStatus.REVIEWER_APPROVAL,
                        WorkflowStatus.CHECKER_APPROVAL,
                    ]
                ),
            )
            .order_by(WorkflowInstance.created_at.desc())
        ).all()
    )
    pending_gst_runs = list(
        db.scalars(
            select(GstReconciliationRun).where(
                GstReconciliationRun.organization_id == org_id,
                GstReconciliationRun.review_status == GstReviewStatus.PENDING_REVIEW,
            )
        ).all()
    )
    pending_notices = list(
        db.scalars(
            select(GstNoticeRecord).where(
                GstNoticeRecord.organization_id == org_id,
                GstNoticeRecord.status.notin_([GstNoticeStatus.APPROVED, GstNoticeStatus.REJECTED]),
            )
        ).all()
    )
    pending_approvals_items: list[dict[str, Any]] = [
        {
            "id": str(w.id),
            "title": w.title,
            "module": w.resource_type,
            "source": w.resource_type,
            "stage": w.status.value,
            "status": w.status.value,
            "amount": f"{Decimal(w.amount or 0):.2f}",
            "created_at": w.created_at.isoformat(),
            "href": "/approvals",
        }
        for w in pending_workflows[:10]
    ]
    for gr in pending_gst_runs[:5]:
        pending_approvals_items.append(
            {
                "id": str(gr.id),
                "title": f"GST Reconciliation Review ({gr.return_period})",
                "module": "gst",
                "source": "gst",
                "stage": gr.review_status.value,
                "status": gr.review_status.value,
                "amount": f"{gr.total_tax_variance:.2f}",
                "created_at": gr.created_at.isoformat(),
                "href": "/gst",
            }
        )
    pending_approvals_count = len(pending_workflows) + len(pending_gst_runs) + len(pending_notices)

    # Failed Automation Executions (Workflows, Tally Sync Jobs, Documents)
    failed_workflows = list(
        db.scalars(
            select(WorkflowInstance)
            .where(
                WorkflowInstance.organization_id == org_id,
                WorkflowInstance.status == WorkflowStatus.FAILED,
            )
            .order_by(WorkflowInstance.updated_at.desc())
        ).all()
    )
    failed_jobs = list(
        db.scalars(
            select(TallySyncJob)
            .where(
                TallySyncJob.organization_id == org_id,
                TallySyncJob.status.in_([TallyJobStatus.FAILED, TallyJobStatus.DEAD_LETTER]),
            )
            .order_by(TallySyncJob.updated_at.desc())
        ).all()
    )
    failed_docs = list(
        db.scalars(
            select(DocumentRecord)
            .where(
                DocumentRecord.organization_id == org_id,
                DocumentRecord.status == DocumentStatus.FAILED,
            )
            .order_by(DocumentRecord.updated_at.desc())
        ).all()
    )
    failed_items: list[dict[str, Any]] = [
        {
            "id": str(w.id),
            "source": "workflow",
            "title": w.title,
            "error": (
                w.rejection_reason
                or str((w.payload or {}).get("error") or "Workflow execution failed")
            ),
            "occurred_at": w.updated_at.isoformat(),
            "href": "/approvals",
        }
        for w in failed_workflows[:10]
    ]
    for j in failed_jobs[:10]:
        failed_items.append(
            {
                "id": str(j.id),
                "source": "tally_sync",
                "title": f"Tally Job: {j.operation.value}",
                "error": j.error_message or "Agent execution failed",
                "occurred_at": j.updated_at.isoformat(),
                "href": "/integrations",
            }
        )
    for d in failed_docs[:10]:
        failed_items.append(
            {
                "id": str(d.id),
                "source": "document",
                "title": f"Document: {d.filename}",
                "error": "Document intelligence processing failed",
                "occurred_at": d.updated_at.isoformat(),
                "href": "/documents",
            }
        )
    failed_executions_count = len(failed_workflows) + len(failed_jobs) + len(failed_docs)

    # Reconciliation Status (Bank + GST)
    bank_imports = list(
        db.scalars(
            select(BankStatementImport)
            .where(BankStatementImport.organization_id == org_id)
            .order_by(BankStatementImport.created_at.desc())
        ).all()
    )
    bank_total_txns = sum(b.total_transactions for b in bank_imports)
    bank_matched_txns = sum(b.matched_transactions for b in bank_imports)
    bank_unmatched_txns = sum(b.unmatched_transactions for b in bank_imports)
    bank_match_pct = (
        round((bank_matched_txns / bank_total_txns) * 100.0, 2) if bank_total_txns > 0 else 0.0
    )

    latest_gst = db.scalar(
        select(GstReconciliationRun)
        .where(GstReconciliationRun.organization_id == org_id)
        .order_by(GstReconciliationRun.created_at.desc())
    )

    # Upcoming Payment Obligations (AP Aging, Unpaid TDS, Pending GST Notice, Approved Payroll)
    obligations: list[dict[str, Any]] = []
    for ap in sorted(open_ap, key=lambda x: x.due_date)[:15]:
        obligations.append(
            {
                "id": str(ap.id),
                "category": "Payable Invoice",
                "party": ap.party_name,
                "reference": ap.invoice_number,
                "due_date": ap.due_date.isoformat(),
                "amount": f"{ap.outstanding_amount:.2f}",
                "status": "overdue" if ap.due_date < today else "upcoming",
                "href": "/payables",
            }
        )
    tds_rows = list(
        db.scalars(
            select(TdsMonthlySummary).where(
                TdsMonthlySummary.organization_id == org_id,
                TdsMonthlySummary.payment_status != TdsPaymentStatus.PAID,
            )
        ).all()
    )
    for t in tds_rows:
        tds_liability = max(t.total_computed_tds, t.total_tally_deducted_tds)
        bal = round_money(max(Decimal("0"), tds_liability - t.total_paid_tds))
        if bal > 0:
            obligations.append(
                {
                    "id": str(t.id),
                    "category": "TDS Remittance",
                    "party": f"Period {t.period_month}",
                    "reference": f"TDS-{t.period_month}",
                    "due_date": t.payment_due_date.isoformat(),
                    "amount": f"{bal:.2f}",
                    "status": "overdue" if t.payment_due_date < today else t.payment_status.value,
                    "href": "/tds",
                }
            )
    for n in pending_notices:
        obligations.append(
            {
                "id": str(n.id),
                "category": f"GST Notice ({n.notice_type})",
                "party": n.gstin or "GST Department",
                "reference": n.notice_number,
                "due_date": n.response_due_date.isoformat(),
                "amount": f"{n.demanded_tax_amount:.2f}",
                "status": "overdue" if n.response_due_date < today else n.status.value,
                "href": "/gst",
            }
        )
    payroll_runs = list(
        db.scalars(
            select(PayrollRun).where(
                PayrollRun.organization_id == org_id,
                PayrollRun.status.in_(
                    [PayrollRunStatus.APPROVED, PayrollRunStatus.PENDING_CHECKER]
                ),
            )
        ).all()
    )
    for pr in payroll_runs:
        obligations.append(
            {
                "id": str(pr.id),
                "category": "Monthly Payroll",
                "party": f"{pr.total_employees} Employees",
                "reference": f"PAY-{pr.pay_period}",
                "due_date": pr.run_date.isoformat(),
                "amount": f"{pr.total_net_salary:.2f}",
                "status": pr.status.value,
                "href": "/payroll",
            }
        )
    obligations.sort(key=lambda o: o["due_date"])

    # Recent Activity from AuditLog
    recent_audits = list(
        db.scalars(
            select(AuditLog)
            .where(AuditLog.organization_id == org_id)
            .order_by(AuditLog.created_at.desc())
            .limit(15)
        ).all()
    )
    recent_activity = [
        {
            "id": str(a.id),
            "action": a.action,
            "resource_type": a.resource_type,
            "resource_id": a.resource_id,
            "created_at": a.created_at.isoformat(),
            "details": a.after_state or {},
        }
        for a in recent_audits
    ]

    chart_series = [
        {
            "period": period,
            "sales": float(round_money(vals["sales"])),
            "purchases": float(round_money(vals["purchases"])),
        }
        for period, vals in sorted(monthly_series.items())[-6:]
    ]

    connections = list(
        db.scalars(
            select(TallyConnection).where(
                TallyConnection.organization_id == org_id, TallyConnection.is_active.is_(True)
            )
        ).all()
    )

    return {
        "as_of_date": today.isoformat(),
        "total_sales": f"{total_sales:.2f}",
        "sales_count": sales_count,
        "total_purchases": f"{total_purchases:.2f}",
        "purchases_count": purchases_count,
        "total_receivables": f"{total_receivables:.2f}",
        "overdue_receivables": f"{overdue_receivables:.2f}",
        "open_receivables_count": len(open_ar),
        "total_payables": f"{total_payables:.2f}",
        "overdue_payables": f"{overdue_payables:.2f}",
        "open_payables_count": len(open_ap),
        "pending_approvals_count": pending_approvals_count,
        "pending_approvals": pending_approvals_items,
        "failed_executions_count": failed_executions_count,
        "failed_executions": failed_items,
        "reconciliation_status": {
            "bank_statements_count": len(bank_imports),
            "bank_total_transactions": bank_total_txns,
            "bank_matched_transactions": bank_matched_txns,
            "bank_unmatched_transactions": bank_unmatched_txns,
            "bank_match_percent": bank_match_pct,
            "gst_latest_period": latest_gst.return_period if latest_gst else None,
            "gst_accuracy_percent": (
                float(latest_gst.match_accuracy_percent) if latest_gst else None
            ),
            "gst_exceptions_count": latest_gst.exception_count if latest_gst else 0,
            "gst_eligible_itc": f"{latest_gst.total_itc_eligible:.2f}" if latest_gst else "0.00",
        },
        "tally_connections_online": sum(
            1 for c in connections if c.status == TallyConnectionStatus.ONLINE
        ),
        "tally_connections_total": len(connections),
        "upcoming_obligations": obligations[:20],
        "recent_activity": recent_activity,
        "monthly_cashflow": chart_series,
    }


def seed_development_demo_data(
    db: Session,
    *,
    ctx: TenantContext,
    settings: Settings,
) -> dict[str, Any]:
    """Seed realistic multi-module sample data strictly in development/test environments."""
    if settings.environment not in ("development", "test"):
        raise ForbiddenError(
            "Demonstration seeding is strictly restricted to development/test environments."
        )
    allowed_roles = (
        Role.SUPER_ADMIN,
        Role.ORGANIZATION_OWNER,
        Role.ADMINISTRATOR,
        Role.ACCOUNTANT,
    )
    if ctx.role not in allowed_roles or Permission.INVOICES_EDIT not in ctx.permissions:
        raise ForbiddenError("Insufficient permissions to seed demonstration workspace data.")

    org_id = ctx.organization_id
    today = date.today()
    period_curr = today.strftime("%Y-%m")

    # 1. Tally Connection & Masters
    conn = db.scalar(
        select(TallyConnection).where(
            TallyConnection.organization_id == org_id,
            TallyConnection.name == "Demo Office Tally Bridge",
        )
    )
    seeded_now = conn is None
    if not seeded_now:
        return {
            "seeded": False,
            "message": "Development demo dataset is already loaded for this workspace.",
            "overview": build_unified_overview(db, ctx=ctx),
        }
    if conn is None:
        conn = TallyConnection(
            organization_id=org_id,
            name="Demo Office Tally Bridge",
            tally_company_name="FinPilot Demo Manufacturing Pvt Ltd",
            tally_version="TallyPrime 4.1",
            agent_token_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            token_prefix="fpt_demo",
            status=TallyConnectionStatus.ONLINE,
            last_heartbeat_at=datetime.now(UTC),
            is_active=True,
        )
        db.add(conn)
        db.flush()
        for lname, parent in (
            ("Acme Retail Pvt Ltd", "Sundry Debtors"),
            ("Apex Industrial Suppliers", "Sundry Creditors"),
            ("Domestic Sales", "Sales Accounts"),
            ("Raw Material Purchases", "Purchase Accounts"),
            ("TDS Payable 194J", "Duties & Taxes"),
            ("Output CGST", "Duties & Taxes"),
            ("Output SGST", "Duties & Taxes"),
            ("HDFC Current Account", "Bank Accounts"),
        ):
            db.add(
                TallyMasterRecord(
                    organization_id=org_id,
                    connection_id=conn.id,
                    master_type="ledger",
                    name=lname,
                    parent_name=parent,
                )
            )

    # 2. Sample Sales, Purchase & Receipt Vouchers + Aging Invoices
    v_specs = [
        (
            "DEMO-SAL-01",
            TallyVoucherType.SALES,
            today - timedelta(days=25),
            "Acme Retail Pvt Ltd",
            Decimal("118000.00"),
            "Net 15 | Industrial controllers supply",
        ),
        (
            "DEMO-SAL-02",
            TallyVoucherType.SALES,
            today - timedelta(days=8),
            "Horizon Logistics Ltd",
            Decimal("82600.00"),
            "Net 30 | Annual maintenance batch",
        ),
        (
            "DEMO-PUR-01",
            TallyVoucherType.PURCHASE,
            today - timedelta(days=18),
            "Apex Industrial Suppliers",
            Decimal("59000.00"),
            "Net 30 | Raw material + 194J technical consultancy",
        ),
        (
            "DEMO-PUR-02",
            TallyVoucherType.PURCHASE,
            today - timedelta(days=4),
            "Delta Components LLP",
            Decimal("35400.00"),
            "Net 15 | Electronic subassemblies",
        ),
    ]
    for ref, vtype, vdt, party, amt, narr in v_specs:
        exists_v = db.scalar(
            select(TallyVoucher).where(
                TallyVoucher.organization_id == org_id,
                TallyVoucher.external_reference == ref,
            )
        )
        if exists_v is None:
            v = TallyVoucher(
                organization_id=org_id,
                connection_id=conn.id,
                direction="inbound",
                voucher_type=vtype,
                voucher_number=ref,
                external_reference=ref,
                voucher_date=vdt,
                party_ledger_name=party,
                narration=narr,
                total_amount=amt,
                entries=[
                    {
                        "ledger_name": party,
                        "amount": f"{amt:.2f}",
                        "is_debit": vtype == TallyVoucherType.SALES,
                    },
                    {
                        "ledger_name": (
                            "Domestic Sales"
                            if vtype == TallyVoucherType.SALES
                            else "Raw Material Purchases"
                        ),
                        "amount": f"{amt:.2f}",
                        "is_debit": vtype != TallyVoucherType.SALES,
                    },
                ],
                posting_status=TallyVoucherPostingStatus.SYNCED,
            )
            db.add(v)
            db.flush()

            side = AgingSide.RECEIVABLE if vtype == TallyVoucherType.SALES else AgingSide.PAYABLE
            due = vdt + timedelta(days=15 if "Net 15" in narr else 30)
            db.add(
                AgingInvoiceRecord(
                    organization_id=org_id,
                    tally_connection_id=conn.id,
                    tally_voucher_id=v.id,
                    side=side,
                    party_name=party,
                    invoice_number=ref,
                    invoice_date=vdt,
                    payment_terms_text="Net 15" if "Net 15" in narr else "Net 30",
                    payment_terms_days=15 if "Net 15" in narr else 30,
                    due_date=due,
                    original_amount=amt,
                    paid_amount=Decimal("0.0000"),
                    outstanding_amount=amt,
                    status="open",
                )
            )

    # 3. Sample Bank Statement Reconciliation + TDS + Material Indent + Workflow Approval
    if (
        db.scalar(select(BankStatementImport).where(BankStatementImport.organization_id == org_id))
        is None
    ):
        bs = BankStatementImport(
            organization_id=org_id,
            tally_connection_id=conn.id,
            created_by_user_id=ctx.user_id,
            bank_ledger_name="HDFC Current Account",
            filename="demo_hdfc_statement.xlsx",
            file_format="xlsx",
            file_size_bytes=4096,
            file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
            total_transactions=3,
            matched_transactions=2,
            unmatched_transactions=1,
            duplicate_transactions=0,
        )
        db.add(bs)
        db.flush()
        db.add(
            BankStatementTransaction(
                organization_id=org_id,
                statement_id=bs.id,
                row_number=1,
                txn_date=today - timedelta(days=5),
                description="NEFT FROM ACME RETAIL",
                direction="credit",
                amount=Decimal("50000.0000"),
                reconciliation_status="matched",
            )
        )
        db.add(
            AccountingReconciliationEntry(
                organization_id=org_id,
                tally_connection_id=conn.id,
                external_key=f"demo-rcp-01-{org_id}",
                source_kind="receipt",
                expected_direction="credit",
                entry_date=today - timedelta(days=5),
                voucher_number="DEMO-RCP-01",
                party_name="Acme Retail Pvt Ltd",
                amount=Decimal("50000.0000"),
                matched_amount=Decimal("50000.0000"),
                reconciliation_status="matched",
            )
        )

    has_tds = db.scalar(
        select(TdsMonthlySummary).where(TdsMonthlySummary.organization_id == org_id)
    )
    if has_tds is None:
        due_day = (
            date(today.year, today.month + 1, 7) if today.month < 12 else date(today.year + 1, 1, 7)
        )
        db.add(
            TdsMonthlySummary(
                organization_id=org_id,
                financial_year=f"{today.year}-{str(today.year + 1)[-2:]}",
                period_month=period_curr,
                payment_due_date=due_day,
                total_invoices_scanned=2,
                invoices_with_tds=1,
                invoices_missing_tds=1,
                duplicate_invoices_count=0,
                total_taxable_base=Decimal("80000.0000"),
                total_computed_tds=Decimal("5900.0000"),
                total_tally_deducted_tds=Decimal("4000.0000"),
                total_shortfall_tds=Decimal("1900.0000"),
                total_paid_tds=Decimal("0.0000"),
                section_breakdown=[
                    {
                        "section_code": "194J",
                        "invoice_count": 2,
                        "taxable_base_amount": "80000.0000",
                        "computed_tds_amount": "5900.0000",
                        "tally_deducted_tds_amount": "4000.0000",
                        "shortfall_amount": "1900.0000",
                        "missing_tds_count": 1,
                    }
                ],
            )
        )

    # Sample Material Indent
    if (
        db.scalar(
            select(TradeOrderRecord).where(
                TradeOrderRecord.organization_id == org_id,
                TradeOrderRecord.order_type == "material_indent",
            )
        )
        is None
    ):
        demo_doc = DocumentRecord(
            organization_id=org_id,
            uploaded_by_user_id=ctx.user_id,
            filename="demo_indent_spec.pdf",
            content_type="application/pdf",
            file_size_bytes=1024,
            file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
            storage_path=f"demo/{org_id}/indent.pdf",
            document_type=DocumentType.PURCHASE_ORDER,
            status=DocumentStatus.VALIDATED,
            extracted_data={"note": "Development demo record"},
        )
        db.add(demo_doc)
        db.flush()
        db.add(
            TradeOrderRecord(
                organization_id=org_id,
                source_document_id=demo_doc.id,
                order_type="material_indent",
                order_number="IND-2026-001",
                order_date=today,
                due_date=today + timedelta(days=7),
                party_name="Plant Maintenance Team",
                line_items=[
                    {
                        "description": "Copper Busbar 10mm",
                        "unit": "Mtr",
                        "quantity": "50",
                        "unit_price": "420.00",
                    }
                ],
                total_amount=Decimal("21000.0000"),
                status="pending_review",
            )
        )

    # Sample Pending Approval Workflow
    if (
        db.scalar(select(WorkflowInstance).where(WorkflowInstance.organization_id == org_id))
        is None
    ):
        from app.modules.workflows import service as wf_service
        from app.modules.workflows.schemas import WorkflowDefinitionCreate, WorkflowInstanceCreate

        defn = db.scalar(
            select(WorkflowDefinition).where(
                WorkflowDefinition.organization_id == org_id,
                WorkflowDefinition.code == "demo-invoice-approval",
            )
        )
        if defn is None:
            defn = wf_service.create_workflow_definition(
                db,
                ctx=ctx,
                payload=WorkflowDefinitionCreate(
                    name="Demo Approval Workflow",
                    code="demo-invoice-approval",
                    resource_type="trade_transaction",
                    require_reviewer=True,
                    require_checker=True,
                    allow_self_approval=False,
                    tasks_template=[
                        TaskTemplateItem(
                            task_key="validate_policy",
                            task_name="Validate Policy",
                            task_type="validate_policy",
                            sequence_order=1,
                        )
                    ],
                ),
            )
        wf_service.create_workflow_instance(
            db,
            ctx=ctx,
            payload=WorkflowInstanceCreate(
                definition_id=defn.id,
                resource_type="trade_transaction",
                resource_id=uuid.uuid4(),
                title="Approve Purchase Bill: Apex Industrial Suppliers (DEMO-PUR-01)",
                amount=Decimal("59000.00"),
                submit_immediately=True,
            ),
        )

    # Sample Payroll Employee & Notification Channel
    if db.scalar(select(PayrollEmployee).where(PayrollEmployee.organization_id == org_id)) is None:
        db.add(
            PayrollEmployee(
                organization_id=org_id,
                employee_code="DEMO-EMP-01",
                full_name="Ananya Deshmukh",
                email="ananya@demo.example",
                department="Finance",
                designation="Senior Executive",
                joining_date=today - timedelta(days=180),
                basic_salary=Decimal("15000.0000"),
                hra_amount=Decimal("5000.0000"),
                special_allowance=Decimal("3000.0000"),
            )
        )
    if (
        db.scalar(
            select(IngestionChannelConfig).where(
                IngestionChannelConfig.organization_id == org_id,
                IngestionChannelConfig.channel_type == IngestionChannelType.EMAIL,
            )
        )
        is None
    ):
        db.add(
            IngestionChannelConfig(
                organization_id=org_id,
                channel_type=IngestionChannelType.EMAIL,
                is_enabled=True,
                inbox_address="demo-ap@finpilot.local",
            )
        )

    # Sample Failed Tally Sync Job & GST Reconciliation Run for Overview visibility
    db.add(
        TallySyncJob(
            organization_id=org_id,
            connection_id=conn.id,
            operation=TallyCommandType.FETCH_LEDGERS,
            direction="inbound",
            status=TallyJobStatus.FAILED,
            external_reference="DEMO-SYNC-FAIL-01",
            xml_payload="<ENVELOPE/>",
            attempts=3,
            max_attempts=3,
            error_message="Tally ODBC XML port 9000 timed out during scheduled demo sync",
            created_by_user_id=ctx.user_id,
        )
    )
    db.add(
        GstReconciliationRun(
            organization_id=org_id,
            return_period=period_curr,
            as_of_date=today,
            executed_by_user_id=ctx.user_id,
            total_items_checked=12,
            matched_count=11,
            exception_count=1,
            match_accuracy_percent=Decimal("91.67"),
            total_itc_claimed_books=Decimal("28500.0000"),
            total_itc_eligible=Decimal("26600.0000"),
            total_itc_ineligible=Decimal("1900.0000"),
            total_tax_variance=Decimal("1900.0000"),
            review_status=GstReviewStatus.PENDING_REVIEW,
        )
    )

    record_audit_log(
        db,
        organization_id=org_id,
        actor_user_id=ctx.user_id,
        action="system.demo_seeded",
        resource_type="organization",
        resource_id=org_id,
        after_state={"period": period_curr, "environment": settings.environment},
    )
    db.commit()
    return {
        "seeded": True,
        "message": (
            "Loaded development demonstration dataset across Tally, "
            "Aging, Recon, GST, TDS, and Payroll."
        ),
        "overview": build_unified_overview(db, ctx=ctx),
    }
