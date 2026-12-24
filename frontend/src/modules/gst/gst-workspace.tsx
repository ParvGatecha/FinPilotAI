"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  Download,
  FileSpreadsheet,
  FileText,
  Play,
  Plus,
  ShieldAlert,
  Upload,
} from "lucide-react";
import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  ApiError,
  type GstDashboardData,
  type GstRuleItem,
  apiFetch,
  downloadGstReport,
  uploadGstDatasetFile,
  uploadGstNoticeFile,
} from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";

type TabMode = "recon" | "notices" | "uploads" | "rules";

const CHECK_LABELS: Record<string, string> = {
  all: "All 6 Checks",
  purchase_vs_2b: "1. Purchase vs GSTR-2B",
  sales_vs_1: "2. Sales vs GSTR-1",
  gstr1_vs_3b: "3. GSTR-1 vs GSTR-3B",
  gstr1_vs_ewb: "4. GSTR-1 vs E-Way Bill",
  itc_eligibility: "5. ITC Eligibility & Reversal",
  notice_management: "6. GST Notice Management",
};

export function GstWorkspace() {
  const queryClient = useQueryClient();
  const { accessToken, activeOrganizationId } = useAuth();
  const [tab, setTab] = useState<TabMode>("recon");
  const [returnPeriod, setReturnPeriod] = useState(() => new Date().toISOString().slice(0, 7));
  const [checkFilter, setCheckFilter] = useState("all");
  const [uploadSource, setUploadSource] = useState<
    "gstr1" | "gstr2b" | "gstr3b" | "eway_bill" | "tally_purchase" | "tally_sales"
  >("gstr2b");
  const [datasetFile, setDatasetFile] = useState<File | null>(null);
  const [noticeFile, setNoticeFile] = useState<File | null>(null);
  const [ruleCode, setRuleCode] = useState("GST-TOL-MATCH");
  const [ruleCat, setRuleCat] = useState("tolerance");
  const [ruleTitle, setRuleTitle] = useState("Updated GST Tolerance Policy");
  const [ruleEffFrom, setRuleEffFrom] = useState(() => new Date().toISOString().slice(0, 10));
  const [taxTol, setTaxTol] = useState("1.00");

  const dashQuery = useQuery({
    queryKey: ["gst-dashboard", activeOrganizationId, returnPeriod],
    queryFn: () =>
      apiFetch<GstDashboardData>(
        `/api/v1/gst/dashboard?return_period=${encodeURIComponent(returnPeriod)}`,
        { token: accessToken, organizationId: activeOrganizationId },
      ),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const rulesQuery = useQuery({
    queryKey: ["gst-rules", activeOrganizationId],
    queryFn: () =>
      apiFetch<GstRuleItem[]>("/api/v1/gst/rules", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const invalidate = async () => {
    await queryClient.invalidateQueries({ queryKey: ["gst-dashboard", activeOrganizationId] });
    await queryClient.invalidateQueries({ queryKey: ["gst-rules", activeOrganizationId] });
  };

  const runReconMutation = useMutation({
    mutationFn: () =>
      apiFetch("/api/v1/gst/reconcile", {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: { return_period: returnPeriod, sync_from_tally: true },
      }),
    onSuccess: invalidate,
  });

  const reviewRunMutation = useMutation({
    mutationFn: ({ runId, approve }: { runId: string; approve: boolean }) =>
      apiFetch(`/api/v1/gst/runs/${runId}/review`, {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: {
          approve,
          notes: approve
            ? "Accountant reviewed 6-way GST reconciliation, ITC schedule, and variances."
            : "Returned for ledger or portal adjustment.",
        },
      }),
    onSuccess: invalidate,
  });

  const uploadDatasetMutation = useMutation({
    mutationFn: async () => {
      if (!accessToken || !activeOrganizationId || !datasetFile) return;
      return uploadGstDatasetFile({
        token: accessToken,
        organizationId: activeOrganizationId,
        sourceType: uploadSource,
        returnPeriod,
        file: datasetFile,
      });
    },
    onSuccess: async () => {
      setDatasetFile(null);
      await invalidate();
    },
  });

  const uploadNoticeMutation = useMutation({
    mutationFn: async () => {
      if (!accessToken || !activeOrganizationId || !noticeFile) return;
      return uploadGstNoticeFile({
        token: accessToken,
        organizationId: activeOrganizationId,
        file: noticeFile,
      });
    },
    onSuccess: async () => {
      setNoticeFile(null);
      await invalidate();
    },
  });

  const reviewNoticeMutation = useMutation({
    mutationFn: ({ noticeId, approve }: { noticeId: string; approve: boolean }) =>
      apiFetch(`/api/v1/gst/notices/${noticeId}/review`, {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: {
          approve,
          notes: approve
            ? "Working papers verified for manual portal response."
            : "Requires revised reconciliation evidence.",
        },
      }),
    onSuccess: invalidate,
  });

  const publishRuleMutation = useMutation({
    mutationFn: () =>
      apiFetch("/api/v1/gst/rules", {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: {
          rule_code: ruleCode,
          rule_category: ruleCat,
          title: ruleTitle,
          effective_from: ruleEffFrom,
          parameters: {
            taxable_tolerance: taxTol,
            tax_tolerance: taxTol,
            cross_period_timing_months: 2,
          },
        },
      }),
    onSuccess: invalidate,
  });

  const handleExport = async (format: "xlsx" | "pdf") => {
    const run = dashQuery.data?.latest_run;
    if (!accessToken || !activeOrganizationId || !run) return;
    const blob = await downloadGstReport({
      token: accessToken,
      organizationId: activeOrganizationId,
      runId: run.id,
      format,
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `gst_reconciliation_${run.return_period}.${format}`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const dash = dashQuery.data;
  const run = dash?.latest_run;
  const rules = rulesQuery.data ?? [];
  const filteredItems = (dash?.items ?? []).filter(
    (item) => checkFilter === "all" || item.check_category === checkFilter,
  );
  const errorMsg =
    runReconMutation.error instanceof ApiError
      ? runReconMutation.error.message
      : reviewRunMutation.error instanceof ApiError
        ? reviewRunMutation.error.message
        : uploadDatasetMutation.error instanceof ApiError
          ? uploadDatasetMutation.error.message
          : null;

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
            GST Reconciliation &amp; Compliance
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Reconciles Tally Purchase/Sales against GSTR-1, GSTR-2B, GSTR-3B, E-Way Bills, ITC u/s
            16 &amp; 17(5), and GST Notices.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Input
            type="month"
            value={returnPeriod}
            onChange={(e) => setReturnPeriod(e.target.value)}
            className="w-40"
            aria-label="Return Period"
          />
          <Button onClick={() => runReconMutation.mutate()} disabled={runReconMutation.isPending}>
            <Play className="mr-2 h-4 w-4" />
            Run 6-Way Recon
          </Button>
          <Button variant="outline" disabled={!run} onClick={() => handleExport("xlsx")}>
            <FileSpreadsheet className="mr-2 h-4 w-4" />
            Excel Report
          </Button>
          <Button variant="outline" disabled={!run} onClick={() => handleExport("pdf")}>
            <Download className="mr-2 h-4 w-4" />
            PDF Report
          </Button>
        </div>
      </div>

      <div className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-900">
        <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" />
        <span>
          <strong>Safeguard Active:</strong> Returns (GSTR-1/3B), ITC claims, and GST notice replies
          are never auto-submitted. All final tax conclusions require authorized accountant review.
        </span>
      </div>

      {errorMsg ? (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">
          {errorMsg}
        </div>
      ) : null}

      <div className="grid gap-4 md:grid-cols-4">
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Match Accuracy</CardDescription>
            <CardTitle className="text-2xl text-slate-900">
              {run ? `${Number(run.match_accuracy_percent).toFixed(1)}%` : "-"}
            </CardTitle>
          </CardHeader>
          <CardContent className="text-xs text-slate-500">
            Matched {run?.matched_count ?? 0} / {run?.total_items_checked ?? 0} checks
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Eligible ITC (Verified u/s 16/17)</CardDescription>
            <CardTitle className="text-2xl text-emerald-700">
              {run ? Number(run.total_itc_eligible).toLocaleString("en-IN") : "0.00"}
            </CardTitle>
          </CardHeader>
          <CardContent className="text-xs text-slate-500">
            Books Claimed: {run ? Number(run.total_itc_claimed_books).toLocaleString("en-IN") : "0"}
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Blocked / Reversal ITC</CardDescription>
            <CardTitle className="text-2xl text-amber-700">
              {run
                ? (
                    Number(run.total_itc_ineligible) + Number(run.total_itc_reversal_required)
                  ).toLocaleString("en-IN")
                : "0.00"}
            </CardTitle>
          </CardHeader>
          <CardContent className="text-xs text-slate-500">
            Reversal req:{" "}
            {run ? Number(run.total_itc_reversal_required).toLocaleString("en-IN") : "0.00"}
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Tax Variance &amp; Exceptions</CardDescription>
            <CardTitle className="text-2xl text-slate-900">
              {run ? Number(run.total_tax_variance).toLocaleString("en-IN") : "0.00"}
            </CardTitle>
          </CardHeader>
          <CardContent className="flex items-center justify-between text-xs text-slate-500">
            <span>{run?.exception_count ?? 0} exceptions</span>
            {run ? (
              <Badge variant={run.review_status === "approved" ? "success" : "warning"}>
                {run.review_status}
              </Badge>
            ) : null}
          </CardContent>
        </Card>
      </div>

      <div className="flex flex-wrap gap-2 border-b border-slate-200 pb-3">
        {(
          [
            ["recon", "6-Category Reconciliation & ITC"],
            ["notices", "GST Notice Management"],
            ["uploads", "Return & E-Way Bill Uploads"],
            ["rules", "Versioned GST Rules"],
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

      {tab === "recon" ? (
        <div className="space-y-4">
          {run ? (
            <Card>
              <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                <div>
                  <CardTitle className="text-base">
                    Period {run.return_period} Reconciliation Run
                  </CardTitle>
                  <CardDescription>
                    Rules applied:{" "}
                    {Object.entries(run.rule_versions_used)
                      .map(([k, v]) => `${k} ${v}`)
                      .join(", ")}
                  </CardDescription>
                </div>
                <div className="flex gap-2">
                  <Button
                    size="sm"
                    onClick={() => reviewRunMutation.mutate({ runId: run.id, approve: true })}
                    disabled={run.review_status === "approved"}
                  >
                    <CheckCircle2 className="mr-2 h-4 w-4" />
                    Accountant Approve
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => reviewRunMutation.mutate({ runId: run.id, approve: false })}
                  >
                    Request Revision
                  </Button>
                </div>
              </CardHeader>
              <CardContent className="flex flex-wrap gap-2">
                {Object.entries(CHECK_LABELS).map(([k, label]) => (
                  <Button
                    key={k}
                    size="sm"
                    variant={checkFilter === k ? "default" : "outline"}
                    onClick={() => setCheckFilter(k)}
                  >
                    {label}
                  </Button>
                ))}
              </CardContent>
            </Card>
          ) : null}

          <Card>
            <CardHeader>
              <CardTitle>Reconciliation Statements, Variances &amp; ITC Eligibility</CardTitle>
            </CardHeader>
            <CardContent>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-slate-200 bg-slate-50 text-slate-600">
                    <tr>
                      <th className="px-3 py-2">Check</th>
                      <th className="px-3 py-2">Doc / Party</th>
                      <th className="px-3 py-2">Finding</th>
                      <th className="px-3 py-2">Book Tax</th>
                      <th className="px-3 py-2">Portal Tax</th>
                      <th className="px-3 py-2">Variance</th>
                      <th className="px-3 py-2">ITC Status</th>
                      <th className="px-3 py-2">Explanation</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {filteredItems.map((it) => (
                      <tr key={it.id}>
                        <td className="px-3 py-2 font-medium">{it.check_category}</td>
                        <td className="px-3 py-2">
                          <div className="font-medium">{it.invoice_number}</div>
                          <div className="text-[11px] text-slate-500">{it.party_name || "-"}</div>
                        </td>
                        <td className="px-3 py-2">
                          <Badge
                            variant={it.discrepancy_type === "matched" ? "success" : "warning"}
                          >
                            {it.discrepancy_type !== "matched" ? (
                              <AlertTriangle className="mr-1 h-3 w-3" />
                            ) : null}
                            {it.discrepancy_type}
                          </Badge>
                        </td>
                        <td className="px-3 py-2">{Number(it.book_tax_amount).toFixed(2)}</td>
                        <td className="px-3 py-2">{Number(it.portal_tax_amount).toFixed(2)}</td>
                        <td className="px-3 py-2 font-medium">
                          {Number(it.tax_variance).toFixed(2)}
                        </td>
                        <td className="px-3 py-2">{it.itc_status}</td>
                        <td className="max-w-xs px-3 py-2 text-slate-600">{it.explanation}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </CardContent>
          </Card>
        </div>
      ) : null}

      {tab === "notices" ? (
        <div className="space-y-4">
          <Card>
            <CardHeader>
              <CardTitle className="text-base">
                Upload GST Notice (ASMT-10 / DRC-01 / SCN)
              </CardTitle>
              <CardDescription>
                Extracts notice reference, period, demand, response deadline, and prepares working
                papers for reviewer sign-off.
              </CardDescription>
            </CardHeader>
            <CardContent className="flex flex-wrap items-center gap-3">
              <Input
                type="file"
                accept=".pdf,.txt,.json"
                onChange={(e) => setNoticeFile(e.target.files?.[0] ?? null)}
                className="max-w-sm"
              />
              <Button
                disabled={!noticeFile || uploadNoticeMutation.isPending}
                onClick={() => uploadNoticeMutation.mutate()}
              >
                <FileText className="mr-2 h-4 w-4" />
                Upload &amp; Extract Notice
              </Button>
            </CardContent>
          </Card>

          {(dash?.notices ?? []).map((n) => (
            <Card key={n.id}>
              <CardHeader className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                <div>
                  <CardTitle className="text-base">
                    {n.notice_type} &bull; {n.notice_number}
                  </CardTitle>
                  <CardDescription>
                    Period: {n.tax_period || "-"} &bull; Issue: {n.issue_date} &bull; Due:{" "}
                    <strong>{n.response_due_date}</strong> &bull; Demand Tax:{" "}
                    {Number(n.demanded_tax_amount).toFixed(2)}
                  </CardDescription>
                </div>
                <div className="flex items-center gap-2">
                  <Badge variant={n.status === "approved" ? "success" : "warning"}>
                    {n.status}
                  </Badge>
                  <Button
                    size="sm"
                    onClick={() => reviewNoticeMutation.mutate({ noticeId: n.id, approve: true })}
                    disabled={n.status === "approved"}
                  >
                    Approve Working
                  </Button>
                </div>
              </CardHeader>
              <CardContent className="text-xs text-slate-600">
                Linked Discrepancies: {n.discrepancy_summary.length} &bull; Section:{" "}
                {n.section_invoked || "-"}
              </CardContent>
            </Card>
          ))}
        </div>
      ) : null}

      {tab === "uploads" ? (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Upload Return JSON / Excel / CSV Dataset</CardTitle>
            <CardDescription>
              Fallback ingestion when direct GSTN/GSP API credentials are not linked.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="flex flex-wrap gap-2 text-xs">
              {Object.entries(dash?.dataset_counts ?? {}).map(([src, cnt]) => (
                <Badge key={src} variant="outline">
                  {src}: {cnt}
                </Badge>
              ))}
            </div>
            <div className="grid gap-3 md:grid-cols-3">
              <div>
                <Label>Dataset Source</Label>
                <select
                  className="mt-1 h-9 w-full rounded-md border border-slate-200 px-3 text-sm"
                  value={uploadSource}
                  onChange={(e) => setUploadSource(e.target.value as typeof uploadSource)}
                >
                  <option value="gstr2b">GSTR-2B</option>
                  <option value="gstr1">GSTR-1</option>
                  <option value="gstr3b">GSTR-3B</option>
                  <option value="eway_bill">E-Way Bill</option>
                  <option value="tally_purchase">Purchase Register (Fallback)</option>
                  <option value="tally_sales">Sales Register (Fallback)</option>
                </select>
              </div>
              <div>
                <Label>JSON / XLSX / CSV File</Label>
                <Input
                  type="file"
                  accept=".json,.xlsx,.csv"
                  onChange={(e) => setDatasetFile(e.target.files?.[0] ?? null)}
                />
              </div>
              <div className="flex items-end">
                <Button
                  disabled={!datasetFile || uploadDatasetMutation.isPending}
                  onClick={() => uploadDatasetMutation.mutate()}
                >
                  <Upload className="mr-2 h-4 w-4" />
                  Ingest Dataset
                </Button>
              </div>
            </div>
          </CardContent>
        </Card>
      ) : null}

      {tab === "rules" ? (
        <div className="space-y-4">
          <Card>
            <CardHeader>
              <CardTitle className="text-base">Publish Effective-Dated GST Rule Version</CardTitle>
            </CardHeader>
            <CardContent className="grid gap-3 md:grid-cols-5">
              <div>
                <Label>Rule Code</Label>
                <Input value={ruleCode} onChange={(e) => setRuleCode(e.target.value)} />
              </div>
              <div>
                <Label>Category</Label>
                <Input value={ruleCat} onChange={(e) => setRuleCat(e.target.value)} />
              </div>
              <div>
                <Label>Title</Label>
                <Input value={ruleTitle} onChange={(e) => setRuleTitle(e.target.value)} />
              </div>
              <div>
                <Label>Effective From</Label>
                <Input
                  type="date"
                  value={ruleEffFrom}
                  onChange={(e) => setRuleEffFrom(e.target.value)}
                />
              </div>
              <div>
                <Label>Tax Tolerance</Label>
                <div className="flex gap-2">
                  <Input value={taxTol} onChange={(e) => setTaxTol(e.target.value)} />
                  <Button onClick={() => publishRuleMutation.mutate()}>
                    <Plus className="h-4 w-4" />
                  </Button>
                </div>
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardContent className="pt-6">
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-slate-200 bg-slate-50 text-slate-600">
                    <tr>
                      <th className="px-3 py-2">Code / Ver</th>
                      <th className="px-3 py-2">Category</th>
                      <th className="px-3 py-2">Title</th>
                      <th className="px-3 py-2">Effective Window</th>
                      <th className="px-3 py-2">Status</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {rules.map((r) => (
                      <tr key={r.id}>
                        <td className="px-3 py-2 font-medium">
                          {r.rule_code} v{r.version}
                        </td>
                        <td className="px-3 py-2">{r.rule_category}</td>
                        <td className="px-3 py-2">{r.title}</td>
                        <td className="px-3 py-2">
                          {r.effective_from} &rarr; {r.effective_to ?? "Open"}
                        </td>
                        <td className="px-3 py-2">
                          <Badge variant={r.is_active ? "success" : "outline"}>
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
