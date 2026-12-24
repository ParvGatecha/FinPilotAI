"use client";

import { useQuery } from "@tanstack/react-query";
import { ArrowUpDown, ChevronLeft, ChevronRight, History, RefreshCw, Search } from "lucide-react";
import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { ActionLinkButton, PageHeader, StatePanel } from "@/components/ui/dashboard-primitives";
import { Input } from "@/components/ui/input";
import { ApiError, fetchAuditLogs } from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";

const RESOURCE_FILTERS = [
  { label: "All Resources", value: "" },
  { label: "Trade Transactions", value: "trade_transaction" },
  { label: "Material Indents", value: "trade_order" },
  { label: "Bank Recon", value: "bank_statement_import" },
  { label: "GST Runs", value: "gst_reconciliation_run" },
  { label: "TDS Summaries", value: "tds_monthly_summary" },
  { label: "Payroll Runs", value: "payroll_run" },
];

export function AuditLogsWorkspace() {
  const { accessToken, activeOrganizationId } = useAuth();
  const [search, setSearch] = useState("");
  const [resourceType, setResourceType] = useState("");
  const [sortDir, setSortDir] = useState<"desc" | "asc">("desc");
  const [page, setPage] = useState(1);
  const pageSize = 12;

  const logsQuery = useQuery({
    queryKey: ["audit-logs", activeOrganizationId, search, resourceType, sortDir, page],
    queryFn: () => {
      if (!accessToken || !activeOrganizationId) throw new Error("Auth required");
      return fetchAuditLogs(accessToken, activeOrganizationId, {
        search: search || undefined,
        resource_type: resourceType || undefined,
        sort_dir: sortDir,
        page,
        page_size: pageSize,
      });
    },
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const data = logsQuery.data;
  const totalPages = data ? Math.max(1, Math.ceil(data.total / pageSize)) : 1;

  return (
    <div className="space-y-6">
      <PageHeader
        title="Audit Logs"
        description="Immutable compliance audit trail across document ingestion, approvals, postings, and statutory runs."
        actions={
          accessToken && activeOrganizationId ? (
            <Button
              size="sm"
              variant="outline"
              onClick={() => logsQuery.refetch()}
              disabled={logsQuery.isFetching}
            >
              <RefreshCw
                className={`mr-1.5 h-3.5 w-3.5 ${logsQuery.isFetching ? "animate-spin" : ""}`}
              />
              Refresh
            </Button>
          ) : null
        }
      />

      {!accessToken || !activeOrganizationId ? (
        <StatePanel
          mode="empty"
          title="Sign in to inspect audit logs"
          description="Organization-scoped RBAC is required to view compliance audit records."
          action={<ActionLinkButton href="/login" label="Sign In" />}
        />
      ) : (
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <History className="h-4 w-4 text-indigo-600" />
              Organization Audit Trail
            </CardTitle>
            <CardDescription>
              {data ? `${data.total} immutable audit events recorded` : "Querying audit store..."}
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
              <div className="relative max-w-sm flex-1">
                <Search className="pointer-events-none absolute top-2.5 left-2.5 h-4 w-4 text-slate-400" />
                <Input
                  value={search}
                  onChange={(e) => {
                    setSearch(e.target.value);
                    setPage(1);
                  }}
                  placeholder="Search action, resource type, or ID..."
                  className="pl-8 text-xs"
                />
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <select
                  aria-label="Filter audit logs by resource"
                  value={resourceType}
                  onChange={(e) => {
                    setResourceType(e.target.value);
                    setPage(1);
                  }}
                  className="h-8 rounded-md border border-slate-200 bg-white px-2.5 text-xs"
                >
                  {RESOURCE_FILTERS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => {
                    setSortDir((d) => (d === "desc" ? "asc" : "desc"));
                    setPage(1);
                  }}
                >
                  <ArrowUpDown className="mr-1.5 h-3.5 w-3.5" />
                  {sortDir === "desc" ? "Newest First" : "Oldest First"}
                </Button>
              </div>
            </div>

            {logsQuery.isLoading ? (
              <StatePanel
                mode="loading"
                title="Loading logs"
                description="Fetching audit records..."
              />
            ) : logsQuery.isError ? (
              <StatePanel
                mode="error"
                title="Unable to load audit logs"
                description={
                  logsQuery.error instanceof ApiError
                    ? logsQuery.error.message
                    : "Retry fetching audit events."
                }
                action={
                  <Button size="sm" variant="outline" onClick={() => logsQuery.refetch()}>
                    Retry
                  </Button>
                }
              />
            ) : !data || data.items.length === 0 ? (
              <StatePanel
                mode="empty"
                title="No matching audit events"
                description="Try clearing search filters or perform actions in Accounting, GST, TDS, or Payroll."
              />
            ) : (
              <>
                <div className="overflow-x-auto rounded-lg border border-slate-200">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-slate-200 bg-slate-50 text-slate-600">
                      <tr>
                        <th className="px-3 py-2.5 font-medium">Timestamp</th>
                        <th className="px-3 py-2.5 font-medium">Action</th>
                        <th className="px-3 py-2.5 font-medium">Resource</th>
                        <th className="px-3 py-2.5 font-medium">Details</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {data.items.map((item) => (
                        <tr key={item.id} className="hover:bg-slate-50/70">
                          <td className="px-3 py-2.5 whitespace-nowrap text-slate-500 tabular-nums">
                            {item.created_at.slice(0, 19).replace("T", " ")}
                          </td>
                          <td className="px-3 py-2.5 font-medium text-slate-900">{item.action}</td>
                          <td className="px-3 py-2.5">
                            <div className="flex items-center gap-1.5">
                              <Badge variant="outline">{item.resource_type}</Badge>
                              <span className="max-w-[160px] truncate text-[11px] text-slate-500">
                                {item.resource_id}
                              </span>
                            </div>
                          </td>
                          <td className="max-w-md truncate px-3 py-2.5 text-[11px] text-slate-600">
                            {item.after_state ? JSON.stringify(item.after_state) : "—"}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                <div className="flex items-center justify-between text-xs text-slate-500">
                  <span>
                    Page {page} of {totalPages} ({data.total} total)
                  </span>
                  <div className="flex items-center gap-1.5">
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={page <= 1}
                      onClick={() => setPage((p) => Math.max(1, p - 1))}
                    >
                      <ChevronLeft className="h-3.5 w-3.5" />
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={page >= totalPages}
                      onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                    >
                      <ChevronRight className="h-3.5 w-3.5" />
                    </Button>
                  </div>
                </div>
              </>
            )}
          </CardContent>
        </Card>
      )}
    </div>
  );
}
