"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useQuery } from "@tanstack/react-query";
import { BarChart3, Download, FileSpreadsheet, FileText, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  ActionLinkButton,
  PageHeader,
  StatCard,
  StatePanel,
} from "@/components/ui/dashboard-primitives";
import { type DataColumn, DataTable } from "@/components/ui/data-table";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  type AgingDashboardData,
  ApiError,
  apiFetch,
  downloadCustomerStatement,
  downloadPayrollReport,
  downloadTdsReport,
  fetchUnifiedOverview,
  type PayrollDashboardData,
  type TdsDashboardData,
} from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";

interface ReportCatalogItem {
  id: string;
  name: string;
  module: string;
  period: string;
  status: string;
  href: string;
}

const statementSchema = z.object({
  partyName: z.string().trim().min(1, "Select or enter a customer name"),
  format: z.enum(["pdf", "xlsx"]),
});

function triggerBlobDownload(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

export function ReportsWorkspace() {
  const { accessToken, activeOrganizationId } = useAuth();
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const [downloading, setDownloading] = useState(false);

  const form = useForm<z.infer<typeof statementSchema>>({
    resolver: zodResolver(statementSchema),
    defaultValues: { partyName: "", format: "pdf" },
  });

  const overviewQuery = useQuery({
    queryKey: ["unified-overview", activeOrganizationId],
    queryFn: () => {
      if (!accessToken || !activeOrganizationId) throw new Error("Auth required");
      return fetchUnifiedOverview(accessToken, activeOrganizationId);
    },
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const agingQuery = useQuery({
    queryKey: ["aging-dashboard-reports", activeOrganizationId],
    queryFn: () =>
      apiFetch<AgingDashboardData>("/api/v1/reporting/aging/dashboard", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const tdsQuery = useQuery({
    queryKey: ["tds-dashboard-reports", activeOrganizationId],
    queryFn: () =>
      apiFetch<TdsDashboardData>("/api/v1/tds/dashboard", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const payrollQuery = useQuery({
    queryKey: ["payroll-dashboard-reports", activeOrganizationId],
    queryFn: () =>
      apiFetch<PayrollDashboardData>("/api/v1/payroll/dashboard", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const handleStatementExport = async (values: z.infer<typeof statementSchema>) => {
    if (!accessToken || !activeOrganizationId) return;
    setDownloading(true);
    setDownloadError(null);
    try {
      const blob = await downloadCustomerStatement({
        token: accessToken,
        organizationId: activeOrganizationId,
        partyName: values.partyName,
        format: values.format,
      });
      triggerBlobDownload(blob, `${values.partyName}-statement.${values.format}`);
    } catch (err) {
      setDownloadError(err instanceof ApiError ? err.message : "Failed to download statement.");
    } finally {
      setDownloading(false);
    }
  };

  const tdsSummaries = tdsQuery.data?.monthly_summaries ?? [];
  const payrollRuns = payrollQuery.data?.runs ?? [];
  const partyOptions = [
    ...(agingQuery.data?.customer_aging ?? []),
    ...(agingQuery.data?.vendor_aging ?? []),
  ];

  const catalogRows: ReportCatalogItem[] = [
    ...tdsSummaries.map((t) => ({
      id: `tds-${t.id}`,
      name: `TDS Monthly Working (${t.period_month})`,
      module: "TDS",
      period: t.period_month,
      status: t.payment_status,
      href: "/tds",
    })),
    ...payrollRuns.map((p) => ({
      id: `payroll-${p.id}`,
      name: `Payroll Summary (${p.pay_period})`,
      module: "Payroll",
      period: p.pay_period,
      status: p.status,
      href: "/payroll",
    })),
    ...partyOptions.slice(0, 10).map((pt, idx) => ({
      id: `aging-${idx}-${pt.party_name}`,
      name: `Party Statement: ${pt.party_name}`,
      module: pt.side === "receivable" ? "Receivables" : "Payables",
      period: agingQuery.data?.as_of_date ?? "Current",
      status: Number.parseFloat(pt.total_outstanding) > 0 ? "open" : "settled",
      href: pt.side === "receivable" ? "/receivables" : "/payables",
    })),
  ];

  const columns: DataColumn<ReportCatalogItem>[] = [
    {
      key: "name",
      header: "Report",
      sortValue: (r) => r.name,
      render: (r) => (
        <Link
          href={r.href}
          className="font-medium text-indigo-600 hover:underline dark:text-indigo-400"
        >
          {r.name}
        </Link>
      ),
    },
    {
      key: "module",
      header: "Module",
      sortValue: (r) => r.module,
      render: (r) => <Badge variant="outline">{r.module}</Badge>,
    },
    {
      key: "period",
      header: "Period / Date",
      sortValue: (r) => r.period,
      render: (r) => <span className="text-slate-600 tabular-nums">{r.period}</span>,
    },
    {
      key: "status",
      header: "Status",
      sortValue: (r) => r.status,
      render: (r) => (
        <span className="text-slate-700 capitalize">{r.status.replaceAll("_", " ")}</span>
      ),
    },
    {
      key: "download",
      header: "Export",
      className: "text-right",
      render: (r) => {
        if (r.id.startsWith("payroll-") && accessToken && activeOrganizationId) {
          return (
            <Button
              size="sm"
              variant="outline"
              onClick={async () => {
                const runId = r.id.replace("payroll-", "");
                const blob = await downloadPayrollReport({
                  token: accessToken,
                  organizationId: activeOrganizationId,
                  runId,
                  format: "pdf",
                });
                triggerBlobDownload(blob, `payroll-${r.period}.pdf`);
              }}
            >
              <Download className="mr-1 h-3 w-3" />
              PDF
            </Button>
          );
        }
        if (r.id.startsWith("tds-") && accessToken && activeOrganizationId) {
          return (
            <Button
              size="sm"
              variant="outline"
              onClick={async () => {
                const blob = await downloadTdsReport({
                  token: accessToken,
                  organizationId: activeOrganizationId,
                  periodMonth: r.period,
                  format: "pdf",
                });
                triggerBlobDownload(blob, `tds-${r.period}.pdf`);
              }}
            >
              <Download className="mr-1 h-3 w-3" />
              PDF
            </Button>
          );
        }
        return <ActionLinkButton href={r.href} label="Open" />;
      },
    },
  ];

  return (
    <div className="space-y-6">
      <PageHeader
        title="Reports"
        description="Unified financial exports across AR/AP Aging, TDS returns, GST reconciliations, and Payroll."
        actions={
          accessToken && activeOrganizationId ? (
            <Button
              size="sm"
              variant="outline"
              onClick={() => {
                overviewQuery.refetch();
                agingQuery.refetch();
                tdsQuery.refetch();
                payrollQuery.refetch();
              }}
            >
              <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
              Refresh
            </Button>
          ) : null
        }
      />

      {!accessToken || !activeOrganizationId ? (
        <StatePanel
          mode="empty"
          title="Sign in to access reports"
          description="Select an organization to export live financial statements and statutory packages."
          action={<ActionLinkButton href="/login" label="Sign In" />}
        />
      ) : (
        <>
          <div className="grid gap-4 sm:grid-cols-3">
            <StatCard
              label="Total Reports Available"
              value={String(catalogRows.length)}
              subtext="Generated directly from live tenant subledgers"
              icon={BarChart3}
            />
            <StatCard
              label="TDS Filings Tracked"
              value={String(tdsSummaries.length)}
              subtext="Monthly PDF/XLSX summaries available"
              icon={FileText}
              href="/tds"
            />
            <StatCard
              label="Payroll Runs"
              value={String(payrollRuns.length)}
              subtext="Payslips and monthly summary workbooks"
              icon={FileSpreadsheet}
              href="/payroll"
            />
          </div>

          <Card>
            <CardHeader>
              <CardTitle>Generate Customer Account Statement</CardTitle>
              <CardDescription>
                Download validated PDF or Excel statement directly from aging records
              </CardDescription>
            </CardHeader>
            <CardContent>
              <form
                onSubmit={form.handleSubmit(handleStatementExport)}
                className="grid gap-3 sm:grid-cols-4"
              >
                <div className="sm:col-span-2">
                  <Label htmlFor="rep-party">Customer Name</Label>
                  <Input
                    id="rep-party"
                    list="rep-party-list"
                    placeholder="Enter exact customer name..."
                    {...form.register("partyName")}
                    className="mt-1"
                  />
                  <datalist id="rep-party-list">
                    {(agingQuery.data?.customer_aging ?? []).map((p) => (
                      <option key={p.party_name} value={p.party_name} />
                    ))}
                  </datalist>
                  {form.formState.errors.partyName && (
                    <p className="mt-1 text-xs text-rose-600">
                      {form.formState.errors.partyName.message}
                    </p>
                  )}
                </div>

                <div>
                  <Label htmlFor="rep-format">Export Format</Label>
                  <select
                    id="rep-format"
                    {...form.register("format")}
                    className="mt-1 h-9 w-full rounded-md border border-slate-200 bg-white px-2 text-xs"
                  >
                    <option value="pdf">PDF Statement</option>
                    <option value="xlsx">Excel Workbook (.xlsx)</option>
                  </select>
                </div>

                <div className="flex items-end">
                  <Button type="submit" className="w-full" disabled={downloading}>
                    <Download className="mr-1.5 h-3.5 w-3.5" />
                    {downloading ? "Exporting..." : "Download"}
                  </Button>
                </div>
              </form>
              {downloadError && <p className="mt-2 text-xs text-rose-600">{downloadError}</p>}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Report Directory</CardTitle>
              <CardDescription>
                Search, filter by module, and download active financial packages
              </CardDescription>
            </CardHeader>
            <CardContent>
              <DataTable
                data={catalogRows}
                columns={columns}
                rowKey={(r) => r.id}
                searchValue={(r) => `${r.name} ${r.module} ${r.period}`}
                searchPlaceholder="Search reports..."
                filterValue={(r) => r.module}
                filterOptions={[
                  { label: "Receivables", value: "Receivables" },
                  { label: "Payables", value: "Payables" },
                  { label: "TDS", value: "TDS" },
                  { label: "Payroll", value: "Payroll" },
                ]}
                defaultSortKey="period"
                isLoading={agingQuery.isLoading || tdsQuery.isLoading || payrollQuery.isLoading}
                emptyTitle="No generated reports yet"
                emptyDescription="Sync invoices, run TDS or Payroll calculations to populate exportable packages."
              />
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}
