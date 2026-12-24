"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Bell, Clock, Download, Mail, MessageSquare, RefreshCw } from "lucide-react";
import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  type AgingDashboardData,
  ApiError,
  apiFetch,
  downloadCustomerStatement,
} from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";

export function AgingWorkspace({
  defaultSide = "receivable",
}: {
  defaultSide?: "receivable" | "payable";
} = {}) {
  const queryClient = useQueryClient();
  const { accessToken, activeOrganizationId } = useAuth();
  const [activeSide, setActiveSide] = useState<"receivable" | "payable">(defaultSide);
  const [asOfDate, setAsOfDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [reminderRecipient, setReminderRecipient] = useState("billing@customer.example");
  const [whatsappRecipient, setWhatsappRecipient] = useState("+919876543210");

  const dashboardQuery = useQuery({
    queryKey: ["aging-dashboard", activeOrganizationId, asOfDate],
    queryFn: () =>
      apiFetch<AgingDashboardData>(
        `/api/v1/reporting/aging/dashboard?as_of_date=${encodeURIComponent(asOfDate)}`,
        { token: accessToken, organizationId: activeOrganizationId },
      ),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const invalidate = async () => {
    await queryClient.invalidateQueries({ queryKey: ["aging-dashboard", activeOrganizationId] });
  };

  const syncMutation = useMutation({
    mutationFn: () =>
      apiFetch<AgingDashboardData>("/api/v1/reporting/aging/sync", {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: { refresh_from_tally: false },
      }),
    onSuccess: invalidate,
  });

  const scheduleMutation = useMutation({
    mutationFn: ({
      invoiceId,
      channel,
      recipient,
      kind,
    }: {
      invoiceId: string;
      channel: "email" | "whatsapp_business";
      recipient: string;
      kind: "upcoming" | "overdue";
    }) =>
      apiFetch("/api/v1/reporting/aging/reminders", {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: {
          aging_invoice_id: invoiceId,
          channel,
          recipient,
          reminder_kind: kind,
        },
      }),
    onSuccess: invalidate,
  });

  const processRemindersMutation = useMutation({
    mutationFn: () =>
      apiFetch("/api/v1/reporting/aging/reminders/process", {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    onSuccess: invalidate,
  });

  const handleDownload = async (partyName: string, format: "pdf" | "xlsx") => {
    if (!accessToken || !activeOrganizationId) return;
    const blob = await downloadCustomerStatement({
      token: accessToken,
      organizationId: activeOrganizationId,
      partyName,
      format,
      asOfDate,
    });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `statement_${partyName.toLowerCase().replace(/\s+/g, "_")}.${format}`;
    link.click();
    URL.revokeObjectURL(url);
  };

  const data = dashboardQuery.data;
  const activeSummary =
    activeSide === "receivable" ? data?.receivable_summary : data?.payable_summary;
  const partyRows = (activeSide === "receivable" ? data?.customer_aging : data?.vendor_aging) ?? [];
  const invoiceRows =
    (activeSide === "receivable" ? data?.outstanding_receivables : data?.outstanding_payables) ??
    [];
  const activeError =
    syncMutation.error ?? scheduleMutation.error ?? processRemindersMutation.error;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
            Receivables &amp; Payables Aging
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Track Tally open invoices, payment terms, due dates, 5-bucket aging, customer
            statements, and automated Email/WhatsApp reminders.
          </p>
        </div>

        <div className="flex flex-wrap items-end gap-2">
          <div>
            <Label className="text-xs">As-of Date</Label>
            <Input
              type="date"
              value={asOfDate}
              onChange={(e) => setAsOfDate(e.target.value)}
              className="mt-1 h-8 w-40 text-xs"
            />
          </div>
          <Button
            size="sm"
            variant="outline"
            disabled={syncMutation.isPending}
            onClick={() => syncMutation.mutate()}
          >
            <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
            Sync Tally Invoices &amp; Payments
          </Button>
          <Button
            size="sm"
            disabled={processRemindersMutation.isPending}
            onClick={() => processRemindersMutation.mutate()}
          >
            <Bell className="mr-1.5 h-3.5 w-3.5" />
            Process Due Reminders
          </Button>
        </div>
      </div>

      {activeError instanceof ApiError ? (
        <div className="rounded-md border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          <strong>{activeError.code}:</strong> {activeError.message}
        </div>
      ) : null}

      <div className="flex items-center gap-2">
        <Button
          size="sm"
          variant={activeSide === "receivable" ? "default" : "outline"}
          onClick={() => setActiveSide("receivable")}
        >
          Customer Receivables
        </Button>
        <Button
          size="sm"
          variant={activeSide === "payable" ? "default" : "outline"}
          onClick={() => setActiveSide("payable")}
        >
          Vendor Payables
        </Button>
      </div>

      <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-6">
        {(
          [
            ["Not Due", activeSummary?.not_due ?? "0.00"],
            ["0–30 Days", activeSummary?.days_0_30 ?? "0.00"],
            ["31–60 Days", activeSummary?.days_31_60 ?? "0.00"],
            ["61–90 Days", activeSummary?.days_61_90 ?? "0.00"],
            ["Above 90 Days", activeSummary?.above_90 ?? "0.00"],
            ["Total Outstanding", activeSummary?.total_outstanding ?? "0.00"],
          ] as const
        ).map(([title, val]) => (
          <Card key={title}>
            <CardHeader className="pb-2">
              <CardDescription className="text-xs">{title}</CardDescription>
              <CardTitle className="font-mono text-lg">{val}</CardTitle>
            </CardHeader>
          </Card>
        ))}
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader className="pb-3">
            <CardTitle className="flex items-center gap-2 text-base">
              <Clock className="h-4 w-4 text-amber-600" />
              Upcoming Payment Alerts ({data?.upcoming_alerts.length ?? 0})
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-2 text-xs">
            {(data?.upcoming_alerts ?? []).map((a) => (
              <div
                key={a.aging_invoice_id}
                className="flex items-center justify-between rounded border border-slate-200 p-2"
              >
                <span>
                  <strong>{a.invoice_number}</strong> • {a.party_name} (Due {a.due_date})
                </span>
                <Badge variant="outline">
                  In {a.days_until_due}d • {a.outstanding_amount}
                </Badge>
              </div>
            ))}
            {(data?.upcoming_alerts.length ?? 0) === 0 ? (
              <p className="text-slate-500">No upcoming payments due in window.</p>
            ) : null}
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-3">
            <CardTitle className="flex items-center gap-2 text-base">
              <AlertTriangle className="h-4 w-4 text-rose-600" />
              Overdue Payment Alerts ({data?.overdue_alerts.length ?? 0})
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-2 text-xs">
            {(data?.overdue_alerts ?? []).map((a) => (
              <div
                key={a.aging_invoice_id}
                className="flex items-center justify-between rounded border border-rose-200 bg-rose-50/40 p-2"
              >
                <span>
                  <strong>{a.invoice_number}</strong> • {a.party_name} ({a.overdue_days}d overdue)
                </span>
                <Badge variant="warning">
                  {a.severity.toUpperCase()} • {a.outstanding_amount}
                </Badge>
              </div>
            ))}
            {(data?.overdue_alerts.length ?? 0) === 0 ? (
              <p className="text-slate-500">No overdue balances.</p>
            ) : null}
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">
            {activeSide === "receivable" ? "Customer Aging Report" : "Vendor Aging Report"}
          </CardTitle>
          <CardDescription>Bucketed balances with PDF &amp; Excel statements</CardDescription>
        </CardHeader>
        <CardContent className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-slate-50 text-slate-600">
              <tr>
                <th className="px-3 py-2">Party</th>
                <th className="px-3 py-2 text-right">Not Due</th>
                <th className="px-3 py-2 text-right">0–30d</th>
                <th className="px-3 py-2 text-right">31–60d</th>
                <th className="px-3 py-2 text-right">61–90d</th>
                <th className="px-3 py-2 text-right">&gt;90d</th>
                <th className="px-3 py-2 text-right">Total</th>
                {activeSide === "receivable" ? <th className="px-3 py-2">Statements</th> : null}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {partyRows.map((p) => (
                <tr key={p.party_name}>
                  <td className="px-3 py-2 font-medium text-slate-900">{p.party_name}</td>
                  <td className="px-3 py-2 text-right font-mono">{p.not_due}</td>
                  <td className="px-3 py-2 text-right font-mono">{p.days_0_30}</td>
                  <td className="px-3 py-2 text-right font-mono">{p.days_31_60}</td>
                  <td className="px-3 py-2 text-right font-mono">{p.days_61_90}</td>
                  <td className="px-3 py-2 text-right font-mono">{p.above_90}</td>
                  <td className="px-3 py-2 text-right font-mono font-semibold">
                    {p.total_outstanding}
                  </td>
                  {activeSide === "receivable" ? (
                    <td className="px-3 py-2">
                      <div className="flex gap-1.5">
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => handleDownload(p.party_name, "pdf")}
                        >
                          <Download className="mr-1 h-3 w-3" />
                          PDF
                        </Button>
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => handleDownload(p.party_name, "xlsx")}
                        >
                          <Download className="mr-1 h-3 w-3" />
                          Excel
                        </Button>
                      </div>
                    </td>
                  ) : null}
                </tr>
              ))}
            </tbody>
          </table>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-end justify-between gap-3">
            <div>
              <CardTitle className="text-base">Outstanding Invoices &amp; Reminders</CardTitle>
              <CardDescription>
                Payment terms, calculated due dates, overdue days, and Email/WhatsApp scheduling
              </CardDescription>
            </div>
            <div className="flex gap-2">
              <Input
                value={reminderRecipient}
                onChange={(e) => setReminderRecipient(e.target.value)}
                placeholder="Reminder Email"
                className="h-8 w-44 text-xs"
              />
              <Input
                value={whatsappRecipient}
                onChange={(e) => setWhatsappRecipient(e.target.value)}
                placeholder="WhatsApp Phone"
                className="h-8 w-36 text-xs"
              />
            </div>
          </div>
        </CardHeader>
        <CardContent className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-slate-50 text-slate-600">
              <tr>
                <th className="px-3 py-2">Invoice #</th>
                <th className="px-3 py-2">Party</th>
                <th className="px-3 py-2">Terms</th>
                <th className="px-3 py-2">Due Date</th>
                <th className="px-3 py-2 text-right">Original</th>
                <th className="px-3 py-2 text-right">Paid</th>
                <th className="px-3 py-2 text-right">Outstanding</th>
                <th className="px-3 py-2">Bucket</th>
                <th className="px-3 py-2">Status</th>
                <th className="px-3 py-2">Reminders</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {invoiceRows.map((inv) => (
                <tr key={inv.id}>
                  <td className="px-3 py-2 font-medium">{inv.invoice_number}</td>
                  <td className="px-3 py-2">{inv.party_name}</td>
                  <td className="px-3 py-2">{inv.payment_terms_text}</td>
                  <td className="px-3 py-2 whitespace-nowrap">{inv.due_date}</td>
                  <td className="px-3 py-2 text-right font-mono">{inv.original_amount}</td>
                  <td className="px-3 py-2 text-right font-mono">{inv.paid_amount}</td>
                  <td className="px-3 py-2 text-right font-mono font-semibold">
                    {inv.outstanding_amount}
                  </td>
                  <td className="px-3 py-2">
                    <Badge variant={inv.aging_bucket === "not_due" ? "outline" : "warning"}>
                      {inv.aging_bucket} ({inv.overdue_days}d)
                    </Badge>
                  </td>
                  <td className="px-3 py-2">
                    <Badge variant={inv.status === "paid" ? "success" : "outline"}>
                      {inv.status}
                    </Badge>
                  </td>
                  <td className="px-3 py-2">
                    {inv.status !== "paid" ? (
                      <div className="flex gap-1">
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() =>
                            scheduleMutation.mutate({
                              invoiceId: inv.id,
                              channel: "email",
                              recipient: reminderRecipient,
                              kind: inv.aging_bucket === "not_due" ? "upcoming" : "overdue",
                            })
                          }
                        >
                          <Mail className="mr-1 h-3 w-3" />
                          Email
                        </Button>
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() =>
                            scheduleMutation.mutate({
                              invoiceId: inv.id,
                              channel: "whatsapp_business",
                              recipient: whatsappRecipient,
                              kind: inv.aging_bucket === "not_due" ? "upcoming" : "overdue",
                            })
                          }
                        >
                          <MessageSquare className="mr-1 h-3 w-3" />
                          WA
                        </Button>
                      </div>
                    ) : (
                      <span className="text-slate-400">Settled</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </CardContent>
      </Card>
    </div>
  );
}
