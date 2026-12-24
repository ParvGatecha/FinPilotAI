export type ModuleGroup =
  "Overview" | "Accounting & Operations" | "Compliance & People" | "Governance";

export interface FrontendModuleMeta {
  slug: string;
  label: string;
  description: string;
  href: string;
  group: ModuleGroup;
}

export const FRONTEND_MODULES: readonly FrontendModuleMeta[] = [
  {
    slug: "dashboard",
    label: "Overview",
    description: "Executive KPIs, cashflow trends, pending approvals, and compliance health.",
    href: "/dashboard",
    group: "Overview",
  },
  {
    slug: "sales",
    label: "Sales",
    description: "Sales invoices, orders, credit notes, and customer ledger mappings.",
    href: "/sales",
    group: "Accounting & Operations",
  },
  {
    slug: "purchases",
    label: "Purchases",
    description: "Purchase invoices, vendor bills, debit notes, and ITC validation.",
    href: "/purchases",
    group: "Accounting & Operations",
  },
  {
    slug: "documents",
    label: "Documents",
    description: "OCR document intake, classification, extraction review, and posting.",
    href: "/documents",
    group: "Accounting & Operations",
  },
  {
    slug: "reconciliation",
    label: "Bank Reconciliation",
    description: "1-to-1, 1-to-N, and N-to-1 statement matching and settlement drafts.",
    href: "/reconciliation",
    group: "Accounting & Operations",
  },
  {
    slug: "journals",
    label: "Journal Entries",
    description: "Excel/CSV journal entry preparation, Tally ledger mapping, and posting.",
    href: "/journals",
    group: "Accounting & Operations",
  },
  {
    slug: "work-orders",
    label: "Work Orders",
    description: "Project execution, BOQ measurements, site proofs, and milestone billing.",
    href: "/work-orders",
    group: "Accounting & Operations",
  },
  {
    slug: "receivables",
    label: "Receivables",
    description: "Customer aging buckets, overdue alerts, statements, and reminders.",
    href: "/receivables",
    group: "Accounting & Operations",
  },
  {
    slug: "payables",
    label: "Payables",
    description: "Vendor aging obligations, upcoming due dates, and payment tracking.",
    href: "/payables",
    group: "Accounting & Operations",
  },
  {
    slug: "gst",
    label: "GST",
    description: "GSTR-1/2B/3B reconciliation, E-Way bills, ITC eligibility, and notices.",
    href: "/gst",
    group: "Compliance & People",
  },
  {
    slug: "tds",
    label: "TDS",
    description: "Section-wise withholding summaries, due dates, and challan tracking.",
    href: "/tds",
    group: "Compliance & People",
  },
  {
    slug: "payroll",
    label: "Payroll",
    description: "Employee attendance, statutory deductions, payslips, and salary vouchers.",
    href: "/payroll",
    group: "Compliance & People",
  },
  {
    slug: "material-indent",
    label: "Material Indent",
    description: "Departmental requisitions, approvals, and procurement readiness.",
    href: "/material-indent",
    group: "Compliance & People",
  },
  {
    slug: "approvals",
    label: "Approvals",
    description: "Human-in-the-loop Reviewer and Checker approval queue.",
    href: "/approvals",
    group: "Governance",
  },
  {
    slug: "integrations",
    label: "Integrations",
    description: "Tally Prime connector health, email/WhatsApp ingestion, and sync logs.",
    href: "/integrations",
    group: "Governance",
  },
  {
    slug: "reports",
    label: "Reports",
    description: "Exportable PDF & Excel statements for aging, GST, TDS, and payroll.",
    href: "/reports",
    group: "Governance",
  },
  {
    slug: "audit-logs",
    label: "Audit Logs",
    description: "Immutable organization audit trail across vouchers, approvals, and rules.",
    href: "/audit-logs",
    group: "Governance",
  },
  {
    slug: "settings",
    label: "Settings",
    description: "Organization profile, team RBAC roles, and security preferences.",
    href: "/settings",
    group: "Governance",
  },
] as const;
