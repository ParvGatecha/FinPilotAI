"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Bell,
  CheckCircle2,
  Download,
  FileSpreadsheet,
  Plus,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  ApiError,
  type TdsDashboardData,
  type TdsRuleItem,
  apiFetch,
  downloadTdsReport,
} from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";

type TabMode = "monthly" | "invoices" | "rules";

export function TdsWorkspace() {
  const queryClient = useQueryClient();
  const { accessToken, activeOrganizationId } = useAuth();
  const [tab, setTab] = useState<TabMode>("monthly");
  const [periodFilter, setPeriodFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [challanNumber, setChallanNumber] = useState("CHLN-281-01");
  const [bsrCode, setBsrCode] = useState("0510002");
  const [reminderRecipient, setReminderRecipient] = useState("tax-team@company.example");
  const [newRuleCode, setNewRuleCode] = useState("194J-PROF");
  const [newSectionCode, setNewSectionCode] = useState("194J");
  const [newTitle, setNewTitle] = useState("Professional Services (Custom Rate)");
  const [newRate, setNewRate] = useState("10.00");
  const [newEffectiveFrom, setNewEffectiveFrom] = useState(() =>
    new Date().toISOString().slice(0, 10),
  );
  const [newSingleThr, setNewSingleThr] = useState("0");
  const [newAnnualThr, setNewAnnualThr] = useState("30000");

  const dashQuery = useQuery({
    queryKey: ["tds-dashboard", activeOrganizationId, periodFilter],
    queryFn: () => {
      const qs = periodFilter ? `?period_month=${encodeURIComponent(periodFilter)}` : "";
      return apiFetch<TdsDashboardData>(`/api/v1/tds/dashboard${qs}`, {
        token: accessToken,
        organizationId: activeOrganizationId,
      });
    },
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const rulesQuery = useQuery({
    queryKey: ["tds-rules", activeOrganizationId],
    queryFn: () =>
      apiFetch<TdsRuleItem[]>("/api/v1/tds/rules", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const invalidate = async () => {
    await queryClient.invalidateQueries({ queryKey: ["tds-dashboard", activeOrganizationId] });
    await queryClient.invalidateQueries({ queryKey: ["tds-rules", activeOrganizationId] });
  };

  const syncMutation = useMutation({
    mutationFn: () =>
      apiFetch<TdsDashboardData>("/api/v1/tds/sync", {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: {
          refresh_from_tally: false,
          period_month: periodFilter || null,
        },
      }),
    onSuccess: invalidate,
  });

  const verifyMonthMutation = useMutation({
    mutationFn: ({ periodMonth, ackMissing }: { periodMonth: string; ackMissing: boolean }) =>
      apiFetch(`/api/v1/tds/monthly/${encodeURIComponent(periodMonth)}/verify`, {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: {
          approve: true,
          acknowledge_missing_tds: ackMissing,
          notes: "Verified against Tally vouchers and TDS working rules",
        },
      }),
    onSuccess: invalidate,
  });

  const checkPaymentMutation = useMutation({
    mutationFn: (periodMonth: string) =>
      apiFetch(`/api/v1/tds/monthly/${encodeURIComponent(periodMonth)}/check-tally-payment`, {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    onSuccess: invalidate,
  });

  const markPaidMutation = useMutation({
    mutationFn: (periodMonth: string) =>
      apiFetch(`/api/v1/tds/monthly/${encodeURIComponent(periodMonth)}/mark-paid`, {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: {
          challan_number: challanNumber,
          bsr_code: bsrCode,
          require_tally_payment_match: true,
        },
      }),
    onSuccess: invalidate,
  });

  const scheduleReminderMutation = useMutation({
    mutationFn: (summaryId: string) =>
      apiFetch("/api/v1/tds/reminders", {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: {
          monthly_summary_id: summaryId,
          channel: "email",
          recipient: reminderRecipient,
          reminder_kind: "upcoming",
        },
      }),
    onSuccess: invalidate,
  });

  const processRemindersMutation = useMutation({
    mutationFn: () =>
      apiFetch("/api/v1/tds/reminders/process", {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    onSuccess: invalidate,
  });

  const createRuleMutation = useMutation({
    mutationFn: () =>
      apiFetch("/api/v1/tds/rules", {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: {
          rule_code: newRuleCode,
          section_code: newSectionCode,
          title: newTitle,
          effective_from: newEffectiveFrom,
          rate_percent: Number(newRate),
          single_transaction_threshold: Number(newSingleThr),
          annual_cumulative_threshold: Number(newAnnualThr),
          conditions: {
            payee_types: ["all"],
            exclude_gst_from_base: true,
            ledger_keywords: ["professional", "consultancy"],
          },
        },
      }),
    onSuccess: invalidate,
  });

  const handleExport = async (format: "pdf" | "xlsx", period?: string) => {
    if (!accessToken || !activeOrganizationId) return;
    const blob = await downloadTdsReport({
      token: accessToken,
      organizationId: activeOrganizationId,
      format,
      periodMonth: period || periodFilter || undefined,
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `tds_report_${period || periodFilter || "all"}.${format}`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const dash = dashQuery.data;
  const rules = rulesQuery.data ?? [];
  const filteredInvoices = (dash?.invoices ?? []).filter(
    (item) => statusFilter === "all" || item.deduction_status === statusFilter,
  );
  const errorMsg =
    verifyMonthMutation.error instanceof ApiError
      ? verifyMonthMutation.error.message
      : markPaidMutation.error instanceof ApiError
        ? markPaidMutation.error.message
        : createRuleMutation.error instanceof ApiError
          ? createRuleMutation.error.message
          : null;

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
            TDS Calculation &amp; Compliance Monitoring
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Versioned statutory TDS evaluation from Tally vouchers, monthly working, due-date
            reminders, and Tally challan confirmation.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Input
            type="month"
            value={periodFilter}
            onChange={(e) => setPeriodFilter(e.target.value)}
            className="w-40"
            aria-label="Filter month"
          />
          <Button onClick={() => syncMutation.mutate()} disabled={syncMutation.isPending}>
            <RefreshCw className="mr-2 h-4 w-4" />
            Sync Tally &amp; Evaluate
          </Button>
          <Button variant="outline" onClick={() => handleExport("xlsx")}>
            <FileSpreadsheet className="mr-2 h-4 w-4" />
            Export Excel
          </Button>
          <Button variant="outline" onClick={() => handleExport("pdf")}>
            <Download className="mr-2 h-4 w-4" />
            Export PDF
          </Button>
        </div>
      </div>

      {errorMsg ? (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">
          {errorMsg}
        </div>
      ) : null}

      <div className="grid gap-4 md:grid-cols-4">
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Computed TDS Liability</CardDescription>
            <CardTitle className="text-2xl text-slate-900">
              {dash ? Number(dash.total_computed_tds).toLocaleString("en-IN") : "0.00"}
            </CardTitle>
          </CardHeader>
          <CardContent className="text-xs text-slate-500">
            Tally Deducted:{" "}
            {dash ? Number(dash.total_tally_deducted_tds).toLocaleString("en-IN") : "0.00"}
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Invoices With TDS</CardDescription>
            <CardTitle className="text-2xl text-emerald-700">
              {dash?.invoices_with_tds_count ?? 0}
            </CardTitle>
          </CardHeader>
          <CardContent className="text-xs text-slate-500">
            Total evaluated: {dash?.total_entries ?? 0}
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Missing TDS Alerts</CardDescription>
            <CardTitle className="text-2xl text-amber-700">
              {dash?.invoices_missing_tds_count ?? 0}
            </CardTitle>
          </CardHeader>
          <CardContent className="text-xs text-slate-500">
            Shortfall: {dash ? Number(dash.total_shortfall_tds).toLocaleString("en-IN") : "0.00"}
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Duplicates Excluded</CardDescription>
            <CardTitle className="text-2xl text-slate-900">
              {dash?.duplicate_invoices_count ?? 0}
            </CardTitle>
          </CardHeader>
          <CardContent className="text-xs text-slate-500">
            Active rule versions: {dash?.active_rules_count ?? 0}
          </CardContent>
        </Card>
      </div>

      <div className="flex flex-wrap gap-2 border-b border-slate-200 pb-3">
        {(
          [
            ["monthly", "Monthly Working & Payments"],
            ["invoices", "Invoice-wise TDS Summary"],
            ["rules", "Versioned TDS Business Rules"],
          ] as const
        ).map(([key, label]) => (
          <Button
            key={key}
            variant={tab === key ? "default" : "outline"}
            size="sm"
            onClick={() => setTab(key)}
          >
            {label}
          </Button>
        ))}
      </div>

      {tab === "monthly" ? (
        <div className="space-y-4">
          <Card>
            <CardHeader>
              <CardTitle className="text-base">Remittance &amp; Reminder Controls</CardTitle>
              <CardDescription>
                Challan parameters &amp; recipient used when confirming payment or scheduling
                reminders.
              </CardDescription>
            </CardHeader>
            <CardContent className="grid gap-3 md:grid-cols-4">
              <div>
                <Label>Challan Serial No</Label>
                <Input value={challanNumber} onChange={(e) => setChallanNumber(e.target.value)} />
              </div>
              <div>
                <Label>BSR Code</Label>
                <Input value={bsrCode} onChange={(e) => setBsrCode(e.target.value)} />
              </div>
              <div>
                <Label>Reminder Email Recipient</Label>
                <Input
                  value={reminderRecipient}
                  onChange={(e) => setReminderRecipient(e.target.value)}
                />
              </div>
              <div className="flex items-end">
                <Button
                  variant="outline"
                  onClick={() => processRemindersMutation.mutate()}
                  className="w-full"
                >
                  <Bell className="mr-2 h-4 w-4" />
                  Process Due Reminders
                </Button>
              </div>
            </CardContent>
          </Card>

          {(dash?.monthly_summaries ?? []).map((m) => (
            <Card key={m.id}>
              <CardHeader className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                <div>
                  <CardTitle className="text-lg">
                    Period {m.period_month} (FY {m.financial_year})
                  </CardTitle>
                  <CardDescription>
                    Statutory Due Date: <strong>{m.payment_due_date}</strong> &bull; Invoices:{" "}
                    {m.total_invoices_scanned} &bull; Missing TDS: {m.invoices_missing_tds} &bull;
                    Duplicates: {m.duplicate_invoices_count}
                  </CardDescription>
                </div>
                <div className="flex flex-wrap gap-2">
                  <Badge variant={m.verification_status === "verified" ? "success" : "warning"}>
                    {m.verification_status}
                  </Badge>
                  <Badge variant={m.payment_status === "paid" ? "success" : "outline"}>
                    {m.payment_status}
                  </Badge>
                  {m.payment_recorded_in_tally ? (
                    <Badge variant="default">Tally Payment Detected</Badge>
                  ) : null}
                </div>
              </CardHeader>
              <CardContent className="space-y-4">
                <div className="grid gap-3 text-sm sm:grid-cols-4">
                  <div className="rounded-md bg-slate-50 p-3">
                    <div className="text-xs text-slate-500">Taxable Base</div>
                    <div className="font-semibold">{Number(m.total_taxable_base).toFixed(2)}</div>
                  </div>
                  <div className="rounded-md bg-slate-50 p-3">
                    <div className="text-xs text-slate-500">Computed TDS</div>
                    <div className="font-semibold">{Number(m.total_computed_tds).toFixed(2)}</div>
                  </div>
                  <div className="rounded-md bg-slate-50 p-3">
                    <div className="text-xs text-slate-500">Tally Deducted</div>
                    <div className="font-semibold">
                      {Number(m.total_tally_deducted_tds).toFixed(2)}
                    </div>
                  </div>
                  <div className="rounded-md bg-slate-50 p-3">
                    <div className="text-xs text-slate-500">Paid in Tally</div>
                    <div className="font-semibold">{Number(m.total_paid_tds).toFixed(2)}</div>
                  </div>
                </div>

                {m.section_breakdown.length > 0 ? (
                  <div className="overflow-x-auto rounded-md border border-slate-200">
                    <table className="w-full text-left text-xs">
                      <thead className="bg-slate-50 text-slate-600">
                        <tr>
                          <th className="px-3 py-2">Section</th>
                          <th className="px-3 py-2">Invoices</th>
                          <th className="px-3 py-2">Taxable Base</th>
                          <th className="px-3 py-2">Computed TDS</th>
                          <th className="px-3 py-2">Tally Deducted</th>
                          <th className="px-3 py-2">Missing TDS</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {m.section_breakdown.map((sec) => (
                          <tr key={sec.section_code}>
                            <td className="px-3 py-2 font-medium">{sec.section_code}</td>
                            <td className="px-3 py-2">{sec.invoice_count}</td>
                            <td className="px-3 py-2">
                              {Number(sec.taxable_base_amount).toFixed(2)}
                            </td>
                            <td className="px-3 py-2">
                              {Number(sec.computed_tds_amount).toFixed(2)}
                            </td>
                            <td className="px-3 py-2">
                              {Number(sec.tally_deducted_tds_amount).toFixed(2)}
                            </td>
                            <td className="px-3 py-2">{sec.missing_tds_count}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : null}

                <div className="flex flex-wrap gap-2">
                  <Button
                    size="sm"
                    onClick={() =>
                      verifyMonthMutation.mutate({
                        periodMonth: m.period_month,
                        ackMissing: m.invoices_missing_tds > 0,
                      })
                    }
                    disabled={m.verification_status === "verified"}
                  >
                    <ShieldCheck className="mr-2 h-4 w-4" />
                    Accountant Verify
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => checkPaymentMutation.mutate(m.period_month)}
                  >
                    Check Tally Payment
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => markPaidMutation.mutate(m.period_month)}
                    disabled={m.payment_status === "paid"}
                  >
                    <CheckCircle2 className="mr-2 h-4 w-4" />
                    Mark Completed as Paid
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => scheduleReminderMutation.mutate(m.id)}
                    disabled={m.payment_status === "paid"}
                  >
                    <Bell className="mr-2 h-4 w-4" />
                    Schedule Reminder
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => handleExport("pdf", m.period_month)}
                  >
                    PDF Working
                  </Button>
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      ) : null}

      {tab === "invoices" ? (
        <Card>
          <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <CardTitle>Invoice-wise TDS Summary</CardTitle>
              <CardDescription>
                Shows Tally-deducted vs deterministic TDS computations, missing TDS, and duplicates.
              </CardDescription>
            </div>
            <div className="flex flex-wrap gap-2">
              {["all", "deducted", "missing_tds", "short_deducted", "duplicate"].map((st) => (
                <Button
                  key={st}
                  size="sm"
                  variant={statusFilter === st ? "default" : "outline"}
                  onClick={() => setStatusFilter(st)}
                >
                  {st}
                </Button>
              ))}
            </div>
          </CardHeader>
          <CardContent>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-slate-200 bg-slate-50 text-slate-600">
                  <tr>
                    <th className="px-3 py-2">Invoice</th>
                    <th className="px-3 py-2">Date</th>
                    <th className="px-3 py-2">Party / PAN</th>
                    <th className="px-3 py-2">Section &amp; Rule</th>
                    <th className="px-3 py-2">Taxable Base</th>
                    <th className="px-3 py-2">Rate %</th>
                    <th className="px-3 py-2">Computed TDS</th>
                    <th className="px-3 py-2">Tally TDS</th>
                    <th className="px-3 py-2">Status</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {filteredInvoices.map((inv) => (
                    <tr key={inv.id} className={inv.is_duplicate ? "bg-slate-50/70" : ""}>
                      <td className="px-3 py-2 font-medium">{inv.invoice_number}</td>
                      <td className="px-3 py-2">{inv.invoice_date}</td>
                      <td className="px-3 py-2">
                        <div>{inv.party_name}</div>
                        <div className="text-[11px] text-slate-500">
                          {inv.party_pan || "No PAN"} ({inv.payee_type})
                        </div>
                      </td>
                      <td className="px-3 py-2">
                        {inv.matched_section_code ? (
                          <span>
                            {inv.matched_section_code} ({inv.matched_rule_code} v
                            {inv.matched_rule_version})
                          </span>
                        ) : (
                          "-"
                        )}
                      </td>
                      <td className="px-3 py-2">{Number(inv.taxable_base_amount).toFixed(2)}</td>
                      <td className="px-3 py-2">
                        {Number(inv.applicable_rate_percent).toFixed(2)}%
                      </td>
                      <td className="px-3 py-2 font-medium">
                        {Number(inv.computed_tds_amount).toFixed(2)}
                      </td>
                      <td className="px-3 py-2">
                        {Number(inv.tally_deducted_tds_amount).toFixed(2)}
                      </td>
                      <td className="px-3 py-2">
                        <Badge
                          variant={
                            inv.deduction_status === "missing_tds"
                              ? "warning"
                              : inv.deduction_status === "deducted"
                                ? "success"
                                : "outline"
                          }
                        >
                          {inv.deduction_status === "missing_tds" ? (
                            <AlertTriangle className="mr-1 h-3 w-3" />
                          ) : null}
                          {inv.deduction_status}
                        </Badge>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </CardContent>
        </Card>
      ) : null}

      {tab === "rules" ? (
        <div className="space-y-4">
          <Card>
            <CardHeader>
              <CardTitle className="text-base">Publish Versioned TDS Business Rule</CardTitle>
              <CardDescription>
                Every rate requires section, effective dates, thresholds, and deterministic
                conditions.
              </CardDescription>
            </CardHeader>
            <CardContent className="grid gap-3 md:grid-cols-6">
              <div>
                <Label>Rule Code</Label>
                <Input value={newRuleCode} onChange={(e) => setNewRuleCode(e.target.value)} />
              </div>
              <div>
                <Label>Section</Label>
                <Input value={newSectionCode} onChange={(e) => setNewSectionCode(e.target.value)} />
              </div>
              <div className="md:col-span-2">
                <Label>Title</Label>
                <Input value={newTitle} onChange={(e) => setNewTitle(e.target.value)} />
              </div>
              <div>
                <Label>Rate (%)</Label>
                <Input value={newRate} onChange={(e) => setNewRate(e.target.value)} />
              </div>
              <div>
                <Label>Effective From</Label>
                <Input
                  type="date"
                  value={newEffectiveFrom}
                  onChange={(e) => setNewEffectiveFrom(e.target.value)}
                />
              </div>
              <div>
                <Label>Single Threshold</Label>
                <Input value={newSingleThr} onChange={(e) => setNewSingleThr(e.target.value)} />
              </div>
              <div>
                <Label>Annual Threshold</Label>
                <Input value={newAnnualThr} onChange={(e) => setNewAnnualThr(e.target.value)} />
              </div>
              <div className="flex items-end md:col-span-2">
                <Button onClick={() => createRuleMutation.mutate()}>
                  <Plus className="mr-2 h-4 w-4" />
                  Publish Rule Version
                </Button>
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Active &amp; Historical TDS Rule Versions</CardTitle>
            </CardHeader>
            <CardContent>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-slate-200 bg-slate-50 text-slate-600">
                    <tr>
                      <th className="px-3 py-2">Code / Ver</th>
                      <th className="px-3 py-2">Section</th>
                      <th className="px-3 py-2">Effective Window</th>
                      <th className="px-3 py-2">Rate %</th>
                      <th className="px-3 py-2">Single Thr</th>
                      <th className="px-3 py-2">Annual Thr</th>
                      <th className="px-3 py-2">Status</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {rules.map((r) => (
                      <tr key={r.id}>
                        <td className="px-3 py-2 font-medium">
                          {r.rule_code} v{r.version}
                        </td>
                        <td className="px-3 py-2">{r.section_code}</td>
                        <td className="px-3 py-2">
                          {r.effective_from} &rarr; {r.effective_to ?? "Open"}
                        </td>
                        <td className="px-3 py-2">{Number(r.rate_percent).toFixed(2)}%</td>
                        <td className="px-3 py-2">
                          {Number(r.single_transaction_threshold).toLocaleString("en-IN")}
                        </td>
                        <td className="px-3 py-2">
                          {Number(r.annual_cumulative_threshold).toLocaleString("en-IN")}
                        </td>
                        <td className="px-3 py-2">
                          <Badge variant={r.is_active ? "default" : "outline"}>
                            {r.is_active ? "active" : "superseded"}
                          </Badge>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </CardContent>
          </Card>
        </div>
      ) : null}
    </div>
  );
}
