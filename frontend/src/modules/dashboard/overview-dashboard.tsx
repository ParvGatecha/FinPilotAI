"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  AlertTriangle,
  ArrowDownLeft,
  ArrowUpRight,
  CalendarClock,
  CheckCircle2,
  Clock,
  Database,
  Landmark,
  ReceiptIndianRupee,
  RefreshCw,
  ShieldAlert,
} from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  ActionLinkButton,
  CashflowBarChart,
  PageHeader,
  StatCard,
  StatePanel,
} from "@/components/ui/dashboard-primitives";
import { type DataColumn, DataTable } from "@/components/ui/data-table";
import { Input } from "@/components/ui/input";
import {
  ApiError,
  fetchUnifiedOverview,
  type OverviewObligationItem,
  seedDevelopmentDemo,
} from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";

function formatInr(val: string | number): string {
  const num = typeof val === "number" ? val : Number.parseFloat(val || "0");
  if (!Number.isFinite(num)) return "₹0.00";
  return `₹${num.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function OverviewDashboard() {
  const queryClient = useQueryClient();
  const { accessToken, activeOrganizationId } = useAuth();
  const [asOfDate, setAsOfDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [seedMessage, setSeedMessage] = useState<string | null>(null);
  const [seedError, setSeedError] = useState<string | null>(null);

  const overviewQuery = useQuery({
    queryKey: ["unified-overview", activeOrganizationId, asOfDate],
    queryFn: () => {
      if (!accessToken || !activeOrganizationId) {
        throw new Error("Authentication and organization required");
      }
      return fetchUnifiedOverview(accessToken, activeOrganizationId, asOfDate);
    },
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const seedMutation = useMutation({
    mutationFn: () => {
      if (!accessToken || !activeOrganizationId) {
        throw new Error("Authentication and organization required");
      }
      return seedDevelopmentDemo(accessToken, activeOrganizationId);
    },
    onSuccess: async (res) => {
      setSeedError(null);
      setSeedMessage(res.message);
      await queryClient.invalidateQueries({ queryKey: ["unified-overview", activeOrganizationId] });
    },
    onError: (err) => {
      setSeedMessage(null);
      setSeedError(err instanceof ApiError ? err.message : "Failed to load development demo data.");
    },
  });

  const obligationColumns: DataColumn<OverviewObligationItem>[] = [
    {
      key: "category",
      header: "Obligation",
      sortValue: (row) => row.category,
      render: (row) => (
        <div className="space-y-0.5">
          <Link
            href={row.href}
            className="font-medium text-indigo-600 hover:underline dark:text-indigo-400"
          >
            {row.category}
          </Link>
          <p className="text-[11px] text-slate-500">{row.reference}</p>
        </div>
      ),
    },
    {
      key: "party",
      header: "Counterparty / Scope",
      sortValue: (row) => row.party,
      render: (row) => <span className="font-medium text-slate-900">{row.party}</span>,
    },
    {
      key: "due_date",
      header: "Due Date",
      sortValue: (row) => row.due_date,
      render: (row) => <span className="text-slate-600 tabular-nums">{row.due_date}</span>,
    },
    {
      key: "amount",
      header: "Amount",
      sortValue: (row) => Number.parseFloat(row.amount),
      className: "text-right",
      render: (row) => (
        <span className="font-semibold text-slate-900 tabular-nums">{formatInr(row.amount)}</span>
      ),
    },
    {
      key: "status",
      header: "Status",
      sortValue: (row) => row.status,
      render: (row) => {
        const overdue = row.status === "overdue";
        return (
          <Badge variant={overdue ? "warning" : "outline"} className="capitalize">
            {row.status.replaceAll("_", " ")}
          </Badge>
        );
      },
    },
  ];

  const data = overviewQuery.data;
  const isEmptyTenant =
    data &&
    data.sales_count === 0 &&
    data.purchases_count === 0 &&
    data.open_receivables_count === 0 &&
    data.open_payables_count === 0 &&
    data.pending_approvals_count === 0 &&
    data.upcoming_obligations.length === 0 &&
    data.recent_activity.length === 0;

  return (
    <div className="space-y-6">
      <PageHeader
        title="Overview Dashboard"
        description="Real-time financial position, reconciliations, approvals, and statutory obligations."
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex items-center gap-1.5">
              <label htmlFor="overview-as-of" className="text-xs font-medium text-slate-500">
                As of
              </label>
              <Input
                id="overview-as-of"
                type="date"
                value={asOfDate}
                onChange={(e) => setAsOfDate(e.target.value)}
                className="h-8 w-36 text-xs"
              />
            </div>
            {accessToken && activeOrganizationId && (
              <>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => overviewQuery.refetch()}
                  disabled={overviewQuery.isFetching}
                >
                  <RefreshCw
                    className={`mr-1.5 h-3.5 w-3.5 ${overviewQuery.isFetching ? "animate-spin" : ""}`}
                  />
                  Refresh
                </Button>
                {process.env.NODE_ENV !== "production" && (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => seedMutation.mutate()}
                    disabled={seedMutation.isPending}
                  >
                    <Database className="mr-1.5 h-3.5 w-3.5" />
                    {seedMutation.isPending ? "Seeding..." : "Seed Demo Data"}
                  </Button>
                )}
              </>
            )}
          </div>
        }
      />

      {seedMessage && (
        <div className="flex items-center justify-between rounded-lg border border-emerald-200 bg-emerald-50/80 px-4 py-2.5 text-xs text-emerald-900 dark:border-emerald-900 dark:bg-emerald-950/40 dark:text-emerald-200">
          <span>{seedMessage}</span>
          <button
            type="button"
            onClick={() => setSeedMessage(null)}
            className="font-medium underline"
          >
            Dismiss
          </button>
        </div>
      )}
      {seedError && (
        <div className="flex items-center justify-between rounded-lg border border-rose-200 bg-rose-50/80 px-4 py-2.5 text-xs text-rose-900">
          <span>{seedError}</span>
          <button
            type="button"
            onClick={() => setSeedError(null)}
            className="font-medium underline"
          >
            Dismiss
          </button>
        </div>
      )}

      {!accessToken || !activeOrganizationId ? (
        <StatePanel
          mode="empty"
          title="Connect your workspace"
          description="Sign in and select an organization to inspect live Tally metrics, reconciliations, and approval queues."
          action={
            <div className="flex gap-2">
              <ActionLinkButton href="/login" label="Sign In" />
              <ActionLinkButton href="/onboarding/organization" label="Create Organization" />
            </div>
          }
        />
      ) : overviewQuery.isLoading ? (
        <StatePanel mode="loading" title="Loading overview" description="Fetching metrics..." />
      ) : overviewQuery.isError ? (
        <StatePanel
          mode="error"
          title="Unable to load dashboard metrics"
          description={
            overviewQuery.error instanceof ApiError
              ? overviewQuery.error.message
              : "Verify the backend service is reachable and retry."
          }
          action={
            <Button size="sm" variant="outline" onClick={() => overviewQuery.refetch()}>
              Retry
            </Button>
          }
        />
      ) : !data ? null : (
        <>
          {isEmptyTenant && (
            <Card className="border-indigo-200 bg-indigo-50/60 dark:border-indigo-900 dark:bg-indigo-950/30">
              <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                <div>
                  <CardTitle className="text-sm">
                    Workspace initialized with zero transactions
                  </CardTitle>
                  <CardDescription>
                    Upload invoices, sync Tally Prime vouchers, or seed isolated development demo
                    records to preview analytics.
                  </CardDescription>
                </div>
                <div className="flex flex-wrap gap-2">
                  <ActionLinkButton href="/documents" label="Upload Documents" />
                  <ActionLinkButton href="/integrations" label="Connect Tally" />
                  {process.env.NODE_ENV !== "production" && (
                    <Button
                      size="sm"
                      onClick={() => seedMutation.mutate()}
                      disabled={seedMutation.isPending}
                    >
                      {seedMutation.isPending ? "Seeding..." : "Load Demo Dataset"}
                    </Button>
                  )}
                </div>
              </CardHeader>
            </Card>
          )}

          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
            <StatCard
              label="Total Sales"
              value={formatInr(data.total_sales)}
              subtext={`${data.sales_count} Tally sales vouchers & approved sales invoices`}
              icon={ArrowUpRight}
              href="/sales"
            />
            <StatCard
              label="Total Purchases"
              value={formatInr(data.total_purchases)}
              subtext={`${data.purchases_count} vendor purchase bills & vouchers`}
              icon={ArrowDownLeft}
              href="/purchases"
            />
            <StatCard
              label="Receivables"
              value={formatInr(data.total_receivables)}
              subtext={`${formatInr(data.overdue_receivables)} overdue across ${data.open_receivables_count} open invoices`}
              icon={ReceiptIndianRupee}
              href="/receivables"
              tone={Number.parseFloat(data.overdue_receivables) > 0 ? "warning" : "default"}
            />
            <StatCard
              label="Payables"
              value={formatInr(data.total_payables)}
              subtext={`${formatInr(data.overdue_payables)} overdue across ${data.open_payables_count} vendor bills`}
              icon={CalendarClock}
              href="/payables"
            />
            <StatCard
              label="Pending Approvals"
              value={String(data.pending_approvals_count)}
              subtext="Vouchers, journals, settlements, TDS & payroll awaiting sign-off"
              icon={Clock}
              href="/approvals"
              tone={data.pending_approvals_count > 0 ? "warning" : "success"}
            />
            <StatCard
              label="Failed Executions"
              value={String(data.failed_executions_count)}
              subtext={`${data.tally_connections_online}/${data.tally_connections_total} Tally connectors online`}
              icon={AlertTriangle}
              href="/integrations"
              tone={data.failed_executions_count > 0 ? "danger" : "success"}
            />
          </div>

          <div className="grid gap-6 lg:grid-cols-3">
            <Card className="lg:col-span-2">
              <CardHeader className="flex flex-row items-center justify-between">
                <div>
                  <CardTitle>Sales vs Purchases Trend</CardTitle>
                  <CardDescription>
                    Last 6 active billing periods from posted vouchers
                  </CardDescription>
                </div>
                <div className="flex gap-2">
                  <ActionLinkButton href="/sales" label="Sales" />
                  <ActionLinkButton href="/purchases" label="Purchases" />
                </div>
              </CardHeader>
              <CardContent>
                <CashflowBarChart series={data.monthly_cashflow} />
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle>Reconciliation Status</CardTitle>
                <CardDescription>Live bank statement & GST compliance accuracy</CardDescription>
              </CardHeader>
              <CardContent className="space-y-4 text-xs">
                <div className="rounded-lg border border-slate-200 p-3">
                  <div className="flex items-center justify-between">
                    <span className="flex items-center gap-1.5 font-medium text-slate-800">
                      <Landmark className="h-4 w-4 text-indigo-600" />
                      Bank Reconciliation
                    </span>
                    <Badge
                      variant={
                        data.reconciliation_status.bank_match_percent >= 85 ? "success" : "warning"
                      }
                    >
                      {data.reconciliation_status.bank_match_percent.toFixed(1)}% matched
                    </Badge>
                  </div>
                  <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-slate-100">
                    <div
                      className="h-full bg-indigo-600 transition-all"
                      style={{
                        width: `${Math.min(100, data.reconciliation_status.bank_match_percent)}%`,
                      }}
                    />
                  </div>
                  <p className="mt-2 text-slate-500">
                    {data.reconciliation_status.bank_matched_transactions} matched /{" "}
                    {data.reconciliation_status.bank_unmatched_transactions} unmatched across{" "}
                    {data.reconciliation_status.bank_statements_count} imports
                  </p>
                  <div className="mt-2">
                    <Link
                      href="/reconciliation"
                      className="font-medium text-indigo-600 hover:underline dark:text-indigo-400"
                    >
                      Open Bank Reconciliation →
                    </Link>
                  </div>
                </div>

                <div className="rounded-lg border border-slate-200 p-3">
                  <div className="flex items-center justify-between">
                    <span className="font-medium text-slate-800">
                      GST Return Matching (
                      {data.reconciliation_status.gst_latest_period ?? "No run"})
                    </span>
                    {data.reconciliation_status.gst_accuracy_percent !== null ? (
                      <Badge
                        variant={
                          data.reconciliation_status.gst_accuracy_percent >= 95
                            ? "success"
                            : "warning"
                        }
                      >
                        {data.reconciliation_status.gst_accuracy_percent.toFixed(1)}%
                      </Badge>
                    ) : (
                      <Badge variant="outline">Pending</Badge>
                    )}
                  </div>
                  <p className="mt-2 text-slate-500">
                    Eligible ITC: {formatInr(data.reconciliation_status.gst_eligible_itc)} ·{" "}
                    {data.reconciliation_status.gst_exceptions_count} exception(s)
                  </p>
                  <div className="mt-2">
                    <Link
                      href="/gst"
                      className="font-medium text-indigo-600 hover:underline dark:text-indigo-400"
                    >
                      Review GST Returns →
                    </Link>
                  </div>
                </div>
              </CardContent>
            </Card>
          </div>

          <div className="grid gap-6 lg:grid-cols-2">
            <Card>
              <CardHeader className="flex flex-row items-center justify-between">
                <div>
                  <CardTitle>Pending Approvals & Exceptions</CardTitle>
                  <CardDescription>Items requiring Reviewer / Checker attention</CardDescription>
                </div>
                <ActionLinkButton href="/approvals" label="Open Queue" />
              </CardHeader>
              <CardContent className="space-y-3">
                {data.failed_executions.length > 0 && (
                  <div className="space-y-2 rounded-lg border border-rose-200 bg-rose-50/70 p-3 dark:border-rose-900/70 dark:bg-rose-950/30">
                    <div className="flex items-center gap-1.5 text-xs font-semibold text-rose-800 dark:text-rose-300">
                      <ShieldAlert className="h-4 w-4" />
                      Failed Automation Executions ({data.failed_executions_count})
                    </div>
                    {data.failed_executions.slice(0, 4).map((fx) => (
                      <div key={fx.id} className="flex items-start justify-between gap-2 text-xs">
                        <div>
                          <Link
                            href={fx.href}
                            className="font-medium text-rose-900 hover:underline dark:text-rose-200"
                          >
                            {fx.title}
                          </Link>
                          <p className="text-[11px] text-rose-700 dark:text-rose-400">{fx.error}</p>
                        </div>
                        <Badge variant="outline">{fx.source}</Badge>
                      </div>
                    ))}
                  </div>
                )}

                {data.pending_approvals.length === 0 ? (
                  <div className="flex items-center gap-2 rounded-lg border border-dashed border-slate-200 p-4 text-xs text-slate-500">
                    <CheckCircle2 className="h-4 w-4 text-emerald-500" />
                    All approval queues are currently clear.
                  </div>
                ) : (
                  <div className="divide-y divide-slate-100 rounded-lg border border-slate-200">
                    {data.pending_approvals.slice(0, 6).map((item) => (
                      <div
                        key={item.id}
                        className="flex items-center justify-between px-3 py-2.5 text-xs"
                      >
                        <div>
                          <Link
                            href={item.href}
                            className="font-medium text-slate-900 hover:underline"
                          >
                            {item.title}
                          </Link>
                          <p className="text-[11px] text-slate-500">
                            {item.source ?? item.module ?? "workflow"} ·{" "}
                            {item.created_at.slice(0, 10)}
                          </p>
                        </div>
                        <Badge variant="warning" className="capitalize">
                          {(item.status ?? item.stage ?? "pending").replaceAll("_", " ")}
                        </Badge>
                      </div>
                    ))}
                  </div>
                )}
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="flex flex-row items-center justify-between">
                <div>
                  <CardTitle>Recent Activity</CardTitle>
                  <CardDescription>
                    Immutable organization audit events across modules
                  </CardDescription>
                </div>
                <ActionLinkButton href="/audit-logs" label="All Logs" />
              </CardHeader>
              <CardContent>
                {data.recent_activity.length === 0 ? (
                  <div className="flex items-center gap-2 rounded-lg border border-dashed border-slate-200 p-4 text-xs text-slate-500">
                    <Activity className="h-4 w-4 text-slate-400" />
                    No audit activity recorded yet for this tenant.
                  </div>
                ) : (
                  <div className="divide-y divide-slate-100 rounded-lg border border-slate-200">
                    {data.recent_activity.slice(0, 7).map((act) => (
                      <div
                        key={act.id}
                        className="flex items-center justify-between px-3 py-2 text-xs"
                      >
                        <div className="min-w-0 pr-3">
                          <p className="truncate font-medium text-slate-900">{act.action}</p>
                          <p className="truncate text-[11px] text-slate-500">
                            {act.resource_type} · {act.resource_id}
                          </p>
                        </div>
                        <span className="shrink-0 text-[11px] text-slate-500 tabular-nums">
                          {act.created_at.slice(0, 16).replace("T", " ")}
                        </span>
                      </div>
                    ))}
                  </div>
                )}
              </CardContent>
            </Card>
          </div>

          <Card>
            <CardHeader>
              <CardTitle>Upcoming Payment Obligations</CardTitle>
              <CardDescription>
                Unified due schedule across vendor payables, TDS remittances, GST notices, and
                payroll
              </CardDescription>
            </CardHeader>
            <CardContent>
              <DataTable
                data={data.upcoming_obligations}
                columns={obligationColumns}
                rowKey={(r) => `${r.category}-${r.id}`}
                searchValue={(r) => `${r.category} ${r.party} ${r.reference}`}
                searchPlaceholder="Search party, category, reference..."
                filterValue={(r) => r.category}
                filterOptions={[
                  { label: "Payables", value: "Payable Invoice" },
                  { label: "TDS", value: "TDS Remittance" },
                  { label: "Payroll", value: "Monthly Payroll" },
                ]}
                defaultSortKey="due_date"
                defaultSortDir="asc"
                pageSize={6}
                emptyTitle="No upcoming payment obligations"
                emptyDescription="Vendor dues, unpaid TDS periods, GST demands, and pending payroll runs will appear here."
              />
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}
