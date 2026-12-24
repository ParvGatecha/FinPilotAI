"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  FileSpreadsheet,
  PlusCircle,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  UploadCloud,
  XCircle,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  ApiError,
  apiFetch,
  type JournalImportBatchRecord,
  type JournalMappingRuleRecord,
  type TallyChartOfAccountsRecord,
  uploadJournalSpreadsheet,
} from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";
import { cn } from "@/lib/utils";

const MAPPING_FIELDS = [
  "date",
  "reference",
  "description",
  "ledger",
  "debit",
  "credit",
  "amount",
  "dr_cr",
  "offset_ledger",
] as const;

export function JournalExcelWorkspace() {
  const queryClient = useQueryClient();
  const { accessToken, activeOrganizationId } = useAuth();
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [selectedBatchId, setSelectedBatchId] = useState<string | null>(null);
  const [groupingMode, setGroupingMode] = useState("single_voucher");
  const [defaultOffsetLedger, setDefaultOffsetLedger] = useState("");
  const [useLlm, setUseLlm] = useState(false);

  const [sheetInput, setSheetInput] = useState("");
  const [headerIdxInput, setHeaderIdxInput] = useState("0");
  const [colMapDraft, setColMapDraft] = useState<Record<string, string>>({});

  const [rulePattern, setRulePattern] = useState("");
  const [ruleTargetLedger, setRuleTargetLedger] = useState("");

  const batchesQuery = useQuery({
    queryKey: ["journal-batches", activeOrganizationId],
    queryFn: () =>
      apiFetch<JournalImportBatchRecord[]>("/api/v1/accounting/journals/batches", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
    refetchInterval: (query) => {
      const items = query.state.data ?? [];
      const creating = items.some(
        (b) => b.validation_report?.ledger_creation_status === "creating_ledgers",
      );
      return creating ? 2500 : false;
    },
  });

  const coaQuery = useQuery({
    queryKey: ["journal-coa", activeOrganizationId],
    queryFn: () =>
      apiFetch<TallyChartOfAccountsRecord>("/api/v1/accounting/journals/chart-of-accounts", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const rulesQuery = useQuery({
    queryKey: ["journal-rules", activeOrganizationId],
    queryFn: () =>
      apiFetch<JournalMappingRuleRecord[]>("/api/v1/accounting/journals/rules", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const batches = batchesQuery.data ?? [];
  const activeBatch = batches.find((b) => b.id === selectedBatchId) ?? batches[0] ?? null;

  const prevLedgerStatusRef = useRef<string | undefined>(undefined);

  useEffect(() => {
    if (activeBatch) {
      setSelectedBatchId(activeBatch.id);
      setSheetInput(activeBatch.selected_sheet ?? "");
      setHeaderIdxInput(String(activeBatch.header_row_index));
      const initialMap: Record<string, string> = {};
      for (const f of MAPPING_FIELDS) {
        initialMap[f] = activeBatch.column_mapping[f] ?? "";
      }
      setColMapDraft(initialMap);

      const nextStatus = activeBatch.validation_report?.ledger_creation_status;
      if (prevLedgerStatusRef.current === "creating_ledgers" && nextStatus !== "creating_ledgers") {
        void queryClient.invalidateQueries({ queryKey: ["journal-coa", activeOrganizationId] });
      }
      prevLedgerStatusRef.current = nextStatus;
    }
  }, [activeBatch, activeOrganizationId, queryClient]);

  const invalidateAll = async () => {
    await queryClient.invalidateQueries({ queryKey: ["journal-batches", activeOrganizationId] });
    await queryClient.invalidateQueries({ queryKey: ["journal-coa", activeOrganizationId] });
    await queryClient.invalidateQueries({ queryKey: ["journal-rules", activeOrganizationId] });
  };

  const uploadMutation = useMutation({
    mutationFn: (file: File) =>
      uploadJournalSpreadsheet(file, {
        token: accessToken ?? "",
        organizationId: activeOrganizationId ?? "",
        groupingMode,
        defaultOffsetLedger: defaultOffsetLedger.trim() || undefined,
        useLlmSuggestions: useLlm,
      }),
    onSuccess: async (created) => {
      await invalidateAll();
      setSelectedBatchId(created.id);
    },
  });

  const refreshCoaMutation = useMutation({
    mutationFn: () =>
      apiFetch<TallyChartOfAccountsRecord>(
        "/api/v1/accounting/journals/chart-of-accounts?refresh_from_tally=true",
        { token: accessToken, organizationId: activeOrganizationId },
      ),
    onSuccess: invalidateAll,
  });

  const createRuleMutation = useMutation({
    mutationFn: () =>
      apiFetch<JournalMappingRuleRecord>("/api/v1/accounting/journals/rules", {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: {
          rule_name: `Rule: ${rulePattern}`,
          match_field: "description",
          pattern: rulePattern,
          target_ledger_name: ruleTargetLedger,
        },
      }),
    onSuccess: async () => {
      setRulePattern("");
      await invalidateAll();
    },
  });

  const configureMutation = useMutation({
    mutationFn: (batchId: string) => {
      const mappingPayload: Record<string, string | null> = {};
      for (const f of MAPPING_FIELDS) {
        mappingPayload[f] = colMapDraft[f]?.trim() ? colMapDraft[f].trim() : null;
      }
      return apiFetch<JournalImportBatchRecord>(
        `/api/v1/accounting/journals/batches/${batchId}/configure`,
        {
          method: "PATCH",
          token: accessToken,
          organizationId: activeOrganizationId,
          body: {
            selected_sheet: sheetInput || null,
            header_row_index: Number(headerIdxInput) || 0,
            column_mapping: mappingPayload,
            grouping_mode: groupingMode,
            default_offset_ledger: defaultOffsetLedger.trim() || null,
            use_llm_suggestions: useLlm,
          },
        },
      );
    },
    onSuccess: invalidateAll,
  });

  const mapRowMutation = useMutation({
    mutationFn: ({
      batchId,
      rowId,
      finalLedger,
      isExcluded,
    }: {
      batchId: string;
      rowId: string;
      finalLedger?: string;
      isExcluded?: boolean;
    }) =>
      apiFetch<JournalImportBatchRecord>(
        `/api/v1/accounting/journals/batches/${batchId}/rows/map`,
        {
          method: "PATCH",
          token: accessToken,
          organizationId: activeOrganizationId,
          body: {
            mappings: [
              {
                row_id: rowId,
                final_ledger: finalLedger,
                is_excluded: isExcluded,
              },
            ],
          },
        },
      ),
    onSuccess: invalidateAll,
  });

  const batchActionMutation = useMutation({
    mutationFn: ({
      batchId,
      action,
      rowId,
    }: {
      batchId: string;
      action:
        | "create-missing-ledgers"
        | "accept-suggestions"
        | "exclude-duplicates"
        | "generate-drafts"
        | "reviewer-approve"
        | "checker-approve"
        | "reject"
        | "sync-posting";
      rowId?: string;
    }) => {
      const headersNeedBody =
        action === "generate-drafts" ||
        action === "reviewer-approve" ||
        action === "checker-approve" ||
        action === "reject";
      const querySuffix =
        action === "create-missing-ledgers" && rowId ? `?row_id=${encodeURIComponent(rowId)}` : "";
      return apiFetch<JournalImportBatchRecord>(
        `/api/v1/accounting/journals/batches/${batchId}/${action}${querySuffix}`,
        {
          method: "POST",
          token: accessToken,
          organizationId: activeOrganizationId,
          body: headersNeedBody ? {} : undefined,
        },
      );
    },
    onSuccess: invalidateAll,
  });

  const ledgerNames = coaQuery.data?.ledgers.map((l) => l.name) ?? [];
  const activeError =
    uploadMutation.error ??
    configureMutation.error ??
    mapRowMutation.error ??
    batchActionMutation.error ??
    createRuleMutation.error;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
            Excel Journal Entry Preparation
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Upload expense or cash voucher spreadsheets, map columns to Tally Chart of Accounts,
            validate Dr/Cr totals, and route balanced drafts through Reviewer &amp; Checker
            approval.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button
            size="sm"
            variant="outline"
            disabled={refreshCoaMutation.isPending}
            onClick={() => refreshCoaMutation.mutate()}
          >
            <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
            Sync Tally CoA ({ledgerNames.length} ledgers)
          </Button>
          <input
            ref={fileInputRef}
            type="file"
            accept=".xlsx,.xlsm,.csv"
            className="hidden"
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file) uploadMutation.mutate(file);
              e.target.value = "";
            }}
          />
          <Button
            size="sm"
            disabled={uploadMutation.isPending || !activeOrganizationId}
            onClick={() => fileInputRef.current?.click()}
          >
            <UploadCloud className="mr-1.5 h-3.5 w-3.5" />
            {uploadMutation.isPending ? "Parsing Sheet..." : "Upload XLSX / CSV"}
          </Button>
        </div>
      </div>

      {activeError instanceof ApiError ? (
        <div className="rounded-md border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          <strong>{activeError.code}:</strong> {activeError.message}
        </div>
      ) : null}

      <div className="grid gap-4 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader className="pb-3">
            <CardTitle className="text-base">Upload Options &amp; Mapping Rules</CardTitle>
            <CardDescription>
              Configure voucher grouping, default Cash/Bank offset ledger, and deterministic rules
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid gap-3 md:grid-cols-3">
              <div>
                <Label className="text-xs">Voucher Grouping Mode</Label>
                <select
                  value={groupingMode}
                  onChange={(e) => setGroupingMode(e.target.value)}
                  className="mt-1 h-9 w-full rounded-md border border-slate-200 bg-white px-2 text-xs"
                >
                  <option value="single_voucher">Single Balanced Journal</option>
                  <option value="by_reference">Group by Reference / Voucher No</option>
                  <option value="per_row_with_offset">Expense/Cash Sheet (With Offset)</option>
                </select>
              </div>
              <div>
                <Label className="text-xs">Default Cash/Bank Offset Ledger</Label>
                <Input
                  value={defaultOffsetLedger}
                  onChange={(e) => setDefaultOffsetLedger(e.target.value)}
                  placeholder="e.g. Petty Cash or HDFC Bank"
                  className="mt-1 h-9 text-xs"
                />
              </div>
              <div className="flex items-end pb-1.5">
                <label className="flex items-center gap-2 text-xs text-slate-700">
                  <input
                    type="checkbox"
                    checked={useLlm}
                    onChange={(e) => setUseLlm(e.target.checked)}
                    className="h-4 w-4 rounded border-slate-300"
                  />
                  <Sparkles className="h-3.5 w-3.5 text-amber-600" />
                  Optional LLM suggestions (advisory only)
                </label>
              </div>
            </div>

            <div className="flex flex-wrap items-end gap-2 border-t border-slate-100 pt-3">
              <div className="min-w-44 flex-1">
                <Label className="text-xs">Add Description Keyword Rule</Label>
                <Input
                  value={rulePattern}
                  onChange={(e) => setRulePattern(e.target.value)}
                  placeholder="Keyword e.g. airtel fiber"
                  className="mt-1 h-8 text-xs"
                />
              </div>
              <div className="min-w-44 flex-1">
                <Label className="text-xs">Target Tally Ledger</Label>
                <Input
                  value={ruleTargetLedger}
                  onChange={(e) => setRuleTargetLedger(e.target.value)}
                  placeholder="Exact Tally ledger name"
                  className="mt-1 h-8 text-xs"
                />
              </div>
              <Button
                size="sm"
                variant="outline"
                disabled={!rulePattern.trim() || !ruleTargetLedger.trim()}
                onClick={() => createRuleMutation.mutate()}
              >
                Save Rule
              </Button>
              <span className="text-xs text-slate-500">
                Active org rules: {rulesQuery.data?.length ?? 0}
              </span>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-3">
            <CardTitle className="text-base">Recent Excel Batches</CardTitle>
            <CardDescription>{batches.length} uploaded batch(es)</CardDescription>
          </CardHeader>
          <CardContent className="max-h-52 space-y-2 overflow-y-auto">
            {batches.map((b) => (
              <button
                key={b.id}
                type="button"
                onClick={() => setSelectedBatchId(b.id)}
                className={cn(
                  "w-full rounded-md border p-2.5 text-left text-xs transition-colors",
                  activeBatch?.id === b.id
                    ? "border-slate-900 bg-slate-50"
                    : "border-slate-200 hover:bg-slate-50",
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="flex items-center gap-1.5 font-medium text-slate-900">
                    <FileSpreadsheet className="h-3.5 w-3.5" />
                    {b.filename}
                  </span>
                  <Badge variant="outline">{b.status}</Badge>
                </div>
                <p className="mt-1 text-slate-500">
                  Sheet: {b.selected_sheet} • Rows: {b.total_rows} • Dr {b.debit_total} / Cr{" "}
                  {b.credit_total}
                </p>
              </button>
            ))}
            {batches.length === 0 ? (
              <p className="text-xs text-slate-500">Upload an Excel or CSV sheet to start.</p>
            ) : null}
          </CardContent>
        </Card>
      </div>

      {activeBatch ? (
        <Card>
          <CardHeader>
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <CardTitle className="flex items-center gap-2 text-lg">
                  {activeBatch.filename}
                  <Badge variant={activeBatch.is_balanced ? "success" : "warning"}>
                    {activeBatch.is_balanced ? "Balanced Dr/Cr" : "Unbalanced"}
                  </Badge>
                  <Badge variant="outline">{activeBatch.status}</Badge>
                </CardTitle>
                <CardDescription className="mt-1">
                  Dr {activeBatch.debit_total} vs Cr {activeBatch.credit_total} (Variance{" "}
                  {activeBatch.validation_report.variance ?? "0.00"}) • Valid{" "}
                  {activeBatch.valid_rows}/{activeBatch.total_rows} • Unmapped{" "}
                  {activeBatch.unmapped_rows} • Errors {activeBatch.error_rows} • Duplicates{" "}
                  {activeBatch.duplicate_rows}
                </CardDescription>
              </div>

              <div className="flex flex-wrap gap-2">
                {activeBatch.unmapped_rows > 0 || activeBatch.error_rows > 0 ? (
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={
                      batchActionMutation.isPending ||
                      activeBatch.validation_report.ledger_creation_status === "creating_ledgers"
                    }
                    onClick={() =>
                      batchActionMutation.mutate({
                        batchId: activeBatch.id,
                        action: "create-missing-ledgers",
                      })
                    }
                  >
                    <PlusCircle className="mr-1 h-3.5 w-3.5" />
                    {activeBatch.validation_report.ledger_creation_status === "creating_ledgers"
                      ? "Creating Ledgers in Tally..."
                      : "Create Missing Ledgers in Tally"}
                  </Button>
                ) : null}
                {activeBatch.unmapped_rows > 0 ? (
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() =>
                      batchActionMutation.mutate({
                        batchId: activeBatch.id,
                        action: "accept-suggestions",
                      })
                    }
                  >
                    Accept Suggested Ledgers
                  </Button>
                ) : null}
                {activeBatch.duplicate_rows > 0 ? (
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() =>
                      batchActionMutation.mutate({
                        batchId: activeBatch.id,
                        action: "exclude-duplicates",
                      })
                    }
                  >
                    Exclude Duplicates
                  </Button>
                ) : null}
                {activeBatch.status === "uploaded" || activeBatch.status === "mapped" ? (
                  <Button
                    size="sm"
                    onClick={() =>
                      batchActionMutation.mutate({
                        batchId: activeBatch.id,
                        action: "generate-drafts",
                      })
                    }
                  >
                    <ShieldCheck className="mr-1 h-3.5 w-3.5" />
                    Generate Journal Drafts
                  </Button>
                ) : null}
                {activeBatch.status === "pending_reviewer" ? (
                  <Button
                    size="sm"
                    onClick={() =>
                      batchActionMutation.mutate({
                        batchId: activeBatch.id,
                        action: "reviewer-approve",
                      })
                    }
                  >
                    <CheckCircle2 className="mr-1 h-3.5 w-3.5" />
                    Reviewer Approve
                  </Button>
                ) : null}
                {activeBatch.status === "pending_checker" ? (
                  <Button
                    size="sm"
                    onClick={() =>
                      batchActionMutation.mutate({
                        batchId: activeBatch.id,
                        action: "checker-approve",
                      })
                    }
                  >
                    <CheckCircle2 className="mr-1 h-3.5 w-3.5" />
                    Checker Approve &amp; Post
                  </Button>
                ) : null}
                {activeBatch.draft_vouchers.length > 0 &&
                activeBatch.status !== "posted" &&
                activeBatch.status !== "rejected" ? (
                  <>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() =>
                        batchActionMutation.mutate({
                          batchId: activeBatch.id,
                          action: "reject",
                        })
                      }
                    >
                      <XCircle className="mr-1 h-3.5 w-3.5" />
                      Reject
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() =>
                        batchActionMutation.mutate({
                          batchId: activeBatch.id,
                          action: "sync-posting",
                        })
                      }
                    >
                      <RefreshCw className="mr-1 h-3.5 w-3.5" />
                      Sync Posting
                    </Button>
                  </>
                ) : null}
              </div>
            </div>
          </CardHeader>
          <CardContent className="space-y-5">
            {activeBatch.validation_report.ledger_creation_status === "creating_ledgers" ? (
              <div className="rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
                Creating missing ledgers in TallyPrime and syncing Chart of Accounts... Rows will
                re-validate automatically once Tally confirms.
              </div>
            ) : null}
            {(activeBatch.validation_report.ledger_creation_status === "failed" ||
              activeBatch.validation_report.ledger_creation_status === "ledger_creation_failed") &&
            activeBatch.validation_report.ledger_creation_error ? (
              <div className="rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
                <strong>Ledger creation failed:</strong>{" "}
                {activeBatch.validation_report.ledger_creation_error}
              </div>
            ) : null}
            {(activeBatch.status === "uploaded" || activeBatch.status === "mapped") && (
              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                <div className="flex flex-wrap items-end gap-3">
                  <div>
                    <Label className="text-xs">Worksheet</Label>
                    <select
                      value={sheetInput}
                      onChange={(e) => setSheetInput(e.target.value)}
                      className="mt-1 block h-8 rounded-md border border-slate-200 bg-white px-2 text-xs"
                    >
                      {activeBatch.available_sheets.map((s) => (
                        <option key={s} value={s}>
                          {s}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="w-28">
                    <Label className="text-xs">Header Row (0-idx)</Label>
                    <Input
                      type="number"
                      min={0}
                      value={headerIdxInput}
                      onChange={(e) => setHeaderIdxInput(e.target.value)}
                      className="mt-1 h-8 bg-white text-xs"
                    />
                  </div>
                  {MAPPING_FIELDS.map((field) => (
                    <div key={field} className="w-36">
                      <Label className="text-xs capitalize">{field.replace("_", " ")}</Label>
                      <select
                        value={colMapDraft[field] ?? ""}
                        onChange={(e) =>
                          setColMapDraft((prev) => ({ ...prev, [field]: e.target.value }))
                        }
                        className="mt-1 block h-8 w-full rounded-md border border-slate-200 bg-white px-2 text-xs"
                      >
                        <option value="">-- unmapped --</option>
                        {activeBatch.detected_columns.map((col) => (
                          <option key={col} value={col}>
                            {col}
                          </option>
                        ))}
                      </select>
                    </div>
                  ))}
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => configureMutation.mutate(activeBatch.id)}
                  >
                    Re-Parse Sheet
                  </Button>
                </div>
              </div>
            )}

            <div className="overflow-x-auto rounded-lg border border-slate-200">
              <table className="w-full text-left text-xs">
                <thead className="bg-slate-50 text-slate-600">
                  <tr>
                    <th className="px-3 py-2">#</th>
                    <th className="px-3 py-2">Date</th>
                    <th className="px-3 py-2">Description</th>
                    <th className="px-3 py-2">Source Ledger</th>
                    <th className="px-3 py-2 text-right">Debit</th>
                    <th className="px-3 py-2 text-right">Credit</th>
                    <th className="px-3 py-2">Suggestion</th>
                    <th className="px-3 py-2">Final Tally Ledger</th>
                    <th className="px-3 py-2">Validation</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {activeBatch.rows.map((row) => (
                    <tr
                      key={row.id}
                      className={cn(row.is_excluded && "bg-slate-50 text-slate-400 line-through")}
                    >
                      <td className="px-3 py-2 font-mono">{row.row_number}</td>
                      <td className="px-3 py-2 whitespace-nowrap">{row.entry_date ?? "—"}</td>
                      <td className="max-w-xs px-3 py-2">{row.description ?? "—"}</td>
                      <td className="px-3 py-2">{row.source_ledger_name ?? "—"}</td>
                      <td className="px-3 py-2 text-right font-mono">{row.debit_amount}</td>
                      <td className="px-3 py-2 text-right font-mono">{row.credit_amount}</td>
                      <td className="px-3 py-2">
                        {row.suggested_ledger ? (
                          <span className="inline-flex items-center gap-1">
                            <Badge variant="outline">{row.suggestion_source}</Badge>
                            <span>{row.suggested_ledger}</span>
                          </span>
                        ) : (
                          "—"
                        )}
                      </td>
                      <td className="px-3 py-2">
                        <select
                          aria-label={`Ledger row ${row.row_number}`}
                          disabled={
                            row.is_excluded ||
                            (activeBatch.status !== "uploaded" && activeBatch.status !== "mapped")
                          }
                          value={row.final_ledger ?? ""}
                          onChange={(e) =>
                            mapRowMutation.mutate({
                              batchId: activeBatch.id,
                              rowId: row.id,
                              finalLedger: e.target.value,
                            })
                          }
                          className="h-8 w-44 rounded border border-slate-200 bg-white px-2 text-xs"
                        >
                          <option value="">-- select ledger --</option>
                          {ledgerNames.map((name) => (
                            <option key={name} value={name}>
                              {name}
                            </option>
                          ))}
                        </select>
                      </td>
                      <td className="px-3 py-2">
                        <div className="flex flex-col gap-1">
                          {row.validation_issues.length === 0 ? (
                            <Badge variant="success">Valid</Badge>
                          ) : (
                            row.validation_issues.map((iss, idx) => (
                              <span
                                key={idx}
                                className={cn(
                                  "inline-flex items-center gap-1 text-[11px]",
                                  iss.severity === "error" ? "text-rose-700" : "text-amber-700",
                                )}
                              >
                                <AlertTriangle className="h-3 w-3 shrink-0" />
                                {iss.message}
                              </span>
                            ))
                          )}
                          {!row.is_excluded &&
                          !row.final_ledger &&
                          row.source_ledger_name &&
                          (activeBatch.status === "uploaded" || activeBatch.status === "mapped") ? (
                            <Button
                              type="button"
                              size="sm"
                              variant="outline"
                              className="mt-1 h-7 w-fit px-2 text-[11px]"
                              disabled={
                                batchActionMutation.isPending ||
                                activeBatch.validation_report.ledger_creation_status ===
                                  "creating_ledgers"
                              }
                              onClick={() =>
                                batchActionMutation.mutate({
                                  batchId: activeBatch.id,
                                  action: "create-missing-ledgers",
                                  rowId: row.id,
                                })
                              }
                            >
                              <PlusCircle className="mr-1 h-3 w-3" />
                              {activeBatch.validation_report.ledger_creation_status ===
                              "creating_ledgers"
                                ? "Creating in Tally..."
                                : `Create '${row.source_ledger_name}' in Tally`}
                            </Button>
                          ) : null}
                          {(activeBatch.status === "uploaded" ||
                            activeBatch.status === "mapped") && (
                            <button
                              type="button"
                              className="text-left text-[11px] text-slate-500 underline"
                              onClick={() =>
                                mapRowMutation.mutate({
                                  batchId: activeBatch.id,
                                  rowId: row.id,
                                  isExcluded: !row.is_excluded,
                                })
                              }
                            >
                              {row.is_excluded ? "Include row" : "Exclude row"}
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {activeBatch.draft_vouchers.length > 0 ? (
              <div className="space-y-2">
                <h3 className="text-sm font-medium text-slate-900">
                  Generated Journal Voucher Drafts
                </h3>
                <div className="grid gap-3 md:grid-cols-2">
                  {activeBatch.draft_vouchers.map((d) => (
                    <div key={d.id} className="rounded-lg border border-slate-200 p-3 text-xs">
                      <div className="flex items-center justify-between">
                        <span className="font-semibold text-slate-900">{d.voucher_reference}</span>
                        <Badge variant="outline">{d.status}</Badge>
                      </div>
                      <p className="mt-1 text-slate-600">
                        Date: {d.voucher_date} • Entries: {d.entry_count} • Dr {d.debit_total} / Cr{" "}
                        {d.credit_total}
                      </p>
                      {d.posting_result ? (
                        <pre className="mt-2 overflow-x-auto rounded bg-slate-50 p-2 text-[11px] text-slate-700">
                          {JSON.stringify(d.posting_result, null, 2)}
                        </pre>
                      ) : null}
                    </div>
                  ))}
                </div>
              </div>
            ) : null}
          </CardContent>
        </Card>
      ) : null}
    </div>
  );
}
