"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeftRight,
  CheckCircle2,
  FileText,
  Link2,
  PlusCircle,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  UploadCloud,
  XCircle,
} from "lucide-react";
import { useRef, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  ApiError,
  apiFetch,
  type BankStatementImportRecord,
  type ReconciliationMatchRecord,
  type ReconciliationWorkspaceData,
  uploadBankStatementFile,
} from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";
import { cn } from "@/lib/utils";

type FilterMode = "all" | "matched" | "unmatched" | "partial" | "many_to_one" | "duplicates";

export function ReconciliationWorkspace() {
  const queryClient = useQueryClient();
  const { accessToken, activeOrganizationId } = useAuth();
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [selectedStatementId, setSelectedStatementId] = useState<string | null>(null);
  const [bankLedgerInput, setBankLedgerInput] = useState("HDFC Bank");
  const [bankSearch, setBankSearch] = useState("");
  const [entrySearch, setEntrySearch] = useState("");
  const [filterMode, setFilterMode] = useState<FilterMode>("all");
  const [selectedBankIds, setSelectedBankIds] = useState<string[]>([]);
  const [selectedEntryIds, setSelectedEntryIds] = useState<string[]>([]);
  const [lastSettlementMatchId, setLastSettlementMatchId] = useState<string | null>(null);
  const [matchModeFilter, setMatchModeFilter] = useState<"all" | "automatic" | "manual">("all");

  const statementsQuery = useQuery({
    queryKey: ["recon-statements", activeOrganizationId],
    queryFn: () =>
      apiFetch<BankStatementImportRecord[]>("/api/v1/reconciliation/statements", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const activeStmtId = selectedStatementId ?? statementsQuery.data?.[0]?.id ?? null;

  const workspaceQuery = useQuery({
    queryKey: ["recon-workspace", activeOrganizationId, activeStmtId],
    queryFn: () =>
      apiFetch<ReconciliationWorkspaceData>(
        activeStmtId
          ? `/api/v1/reconciliation/workspace?statement_id=${activeStmtId}`
          : "/api/v1/reconciliation/workspace",
        { token: accessToken, organizationId: activeOrganizationId },
      ),
    enabled: Boolean(accessToken && activeOrganizationId),
    refetchInterval: (query) => {
      const data = query.state.data;
      if (!data) return false;
      const creating = data.matches.some(
        (m) => m.explanation.ledger_creation_status === "creating_ledgers",
      );
      return creating ? 2500 : false;
    },
  });

  const invalidateAll = async () => {
    await queryClient.invalidateQueries({ queryKey: ["recon-statements", activeOrganizationId] });
    await queryClient.invalidateQueries({ queryKey: ["recon-workspace", activeOrganizationId] });
  };

  const uploadMutation = useMutation({
    mutationFn: (file: File) =>
      uploadBankStatementFile(file, {
        token: accessToken ?? "",
        organizationId: activeOrganizationId ?? "",
        bankLedgerName: bankLedgerInput.trim() || undefined,
      }),
    onSuccess: async (created) => {
      setSelectedStatementId(created.id);
      setSelectedBankIds([]);
      setSelectedEntryIds([]);
      await invalidateAll();
    },
  });

  const syncTallyMutation = useMutation({
    mutationFn: () =>
      apiFetch("/api/v1/reconciliation/tally-entries/sync", {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    onSuccess: invalidateAll,
  });

  const autoMatchMutation = useMutation({
    mutationFn: (statementId: string) =>
      apiFetch<ReconciliationMatchRecord[]>("/api/v1/reconciliation/matches/auto", {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: { statement_id: statementId },
      }),
    onSuccess: invalidateAll,
  });

  const manualMatchMutation = useMutation({
    mutationFn: () =>
      apiFetch<ReconciliationMatchRecord>("/api/v1/reconciliation/matches/manual", {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: {
          statement_id: activeStmtId,
          bank_transaction_ids: selectedBankIds,
          accounting_entry_ids: selectedEntryIds,
          bank_ledger_name: bankLedgerInput.trim() || undefined,
        },
      }),
    onSuccess: async () => {
      setSelectedBankIds([]);
      setSelectedEntryIds([]);
      await invalidateAll();
    },
  });

  const matchActionMutation = useMutation({
    mutationFn: ({
      matchId,
      action,
    }: {
      matchId: string;
      action:
        | "accept"
        | "reject"
        | "create-missing-ledgers"
        | "prepare-settlement"
        | "reviewer-approve"
        | "checker-approve"
        | "sync-posting";
    }) => {
      const needsBankBody = action === "prepare-settlement" || action === "create-missing-ledgers";
      const needsEmptyBody =
        action === "reject" || action === "reviewer-approve" || action === "checker-approve";
      const body = needsBankBody
        ? { bank_ledger_name: bankLedgerInput.trim() || undefined }
        : needsEmptyBody
          ? {}
          : undefined;
      return apiFetch<ReconciliationMatchRecord>(
        `/api/v1/reconciliation/matches/${matchId}/${action}`,
        {
          method: "POST",
          token: accessToken,
          organizationId: activeOrganizationId,
          body,
        },
      );
    },
    onMutate: ({ matchId, action }) => {
      if (action === "prepare-settlement") {
        setLastSettlementMatchId(matchId);
      }
    },
    onSuccess: async () => {
      setLastSettlementMatchId(null);
      await invalidateAll();
    },
  });

  const workspace = workspaceQuery.data;
  const bankTxns = (workspace?.bank_transactions ?? []).filter((t) => {
    // Keep only rows that still need matching in the upper workbench; matched/settled rows live below.
    if (["matched", "settled"].includes(t.reconciliation_status)) return false;
    const q = bankSearch.trim().toLowerCase();
    const textHit =
      !q ||
      t.description.toLowerCase().includes(q) ||
      (t.utr_number ?? "").toLowerCase().includes(q) ||
      (t.reference_number ?? "").toLowerCase().includes(q) ||
      (t.extracted_party_name ?? "").toLowerCase().includes(q) ||
      t.amount.includes(q);
    if (!textHit) return false;
    if (filterMode === "unmatched")
      return !t.is_duplicate && t.reconciliation_status === "unmatched";
    if (filterMode === "duplicates") return t.is_duplicate;
    if (filterMode === "partial") return t.reconciliation_status === "partial_matched";
    return true;
  });

  const acctEntries = (workspace?.accounting_entries ?? []).filter((e) => {
    // Keep only rows that still need matching in the upper workbench; matched/settled rows live below.
    if (["matched", "settled"].includes(e.reconciliation_status)) return false;
    const q = entrySearch.trim().toLowerCase();
    const textHit =
      !q ||
      (e.party_name ?? "").toLowerCase().includes(q) ||
      (e.voucher_number ?? "").toLowerCase().includes(q) ||
      (e.reference_number ?? "").toLowerCase().includes(q) ||
      (e.narration ?? "").toLowerCase().includes(q) ||
      e.amount.includes(q);
    if (!textHit) return false;
    if (filterMode === "unmatched") return e.reconciliation_status === "unmatched";
    if (filterMode === "partial") return e.reconciliation_status === "partial_matched";
    return true;
  });

  const allMatches = workspace?.matches ?? [];
  const autoMatchCount = allMatches.filter((m) => m.match_mode === "automatic").length;
  const manualMatchCount = allMatches.filter((m) => m.match_mode !== "automatic").length;

  const matches = allMatches.filter((m) => {
    if (
      filterMode === "matched" &&
      !["accepted", "pending_reviewer", "pending_checker", "approved", "posted"].includes(m.status)
    ) {
      return false;
    }
    if (filterMode === "unmatched" && m.status !== "suggested") return false;
    if (filterMode === "partial" && !m.is_partial_payment) return false;
    if (filterMode === "many_to_one" && m.match_type !== "many_to_one") return false;
    if (matchModeFilter === "automatic" && m.match_mode !== "automatic") return false;
    if (matchModeFilter === "manual" && m.match_mode === "automatic") return false;
    return true;
  });

  const toggleId = (id: string, list: string[], setter: (next: string[]) => void) => {
    setter(list.includes(id) ? list.filter((x) => x !== id) : [...list, id]);
  };

  const selectedBankTotal = (workspace?.bank_transactions ?? [])
    .filter((t) => selectedBankIds.includes(t.id))
    .reduce((acc, t) => acc + Number(t.amount), 0);
  const selectedEntryTotal = (workspace?.accounting_entries ?? [])
    .filter((e) => selectedEntryIds.includes(e.id))
    .reduce((acc, e) => acc + Number(e.amount), 0);

  const activeError =
    uploadMutation.error ??
    syncTallyMutation.error ??
    autoMatchMutation.error ??
    manualMatchMutation.error ??
    matchActionMutation.error;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
            Bank Reconciliation
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Import XLSX, CSV, or PDF bank statements, match 1-to-1 / 1-to-many / many-to-1 against
            Tally invoices &amp; bills, review explainable suggestions, and post settlement
            vouchers.
          </p>
        </div>

        <div className="flex flex-wrap items-end gap-2">
          <div className="w-40">
            <Label className="text-xs">Tally Bank Ledger</Label>
            <Input
              value={bankLedgerInput}
              onChange={(e) => setBankLedgerInput(e.target.value)}
              className="mt-1 h-8 text-xs"
            />
          </div>
          <input
            ref={fileInputRef}
            type="file"
            accept=".xlsx,.xlsm,.csv,.pdf"
            className="hidden"
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file) uploadMutation.mutate(file);
              e.target.value = "";
            }}
          />
          <Button
            size="sm"
            variant="outline"
            disabled={syncTallyMutation.isPending}
            onClick={() => syncTallyMutation.mutate()}
          >
            <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
            Sync Tally Entries
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={uploadMutation.isPending || !activeOrganizationId}
            onClick={() => fileInputRef.current?.click()}
          >
            <UploadCloud className="mr-1.5 h-3.5 w-3.5" />
            Upload Statement
          </Button>
          {activeStmtId ? (
            <Button
              size="sm"
              disabled={autoMatchMutation.isPending}
              onClick={() => autoMatchMutation.mutate(activeStmtId)}
            >
              <Sparkles className="mr-1.5 h-3.5 w-3.5" />
              Auto-Match
            </Button>
          ) : null}
        </div>
      </div>

      {activeError instanceof ApiError ? (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          <div>
            <strong>{activeError.code}:</strong> {activeError.message}
          </div>
          {activeError.code === "UNKNOWN_SETTLEMENT_LEDGER" ? (
            <Button
              size="sm"
              variant="outline"
              disabled={matchActionMutation.isPending}
              onClick={() => {
                const targetId =
                  lastSettlementMatchId ?? matches.find((m) => m.status === "accepted")?.id;
                if (targetId) {
                  matchActionMutation.mutate({
                    matchId: targetId,
                    action: "create-missing-ledgers",
                  });
                }
              }}
            >
              <PlusCircle className="mr-1.5 h-3.5 w-3.5" />
              Create Missing Ledgers in Tally
            </Button>
          ) : null}
        </div>
      ) : null}

      <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-200 bg-white p-3">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <Badge variant="success">Matched: {workspace?.summary.matched_count ?? 0}</Badge>
          <Badge variant="warning">Suggested: {workspace?.summary.suggested_count ?? 0}</Badge>
          <Badge variant="outline">
            Unmatched Bank: {workspace?.summary.unmatched_bank_count ?? 0}
          </Badge>
          <Badge variant="outline">
            Unmatched Tally: {workspace?.summary.unmatched_accounting_count ?? 0}
          </Badge>
          <Badge variant="outline">Partial: {workspace?.summary.partial_payment_count ?? 0}</Badge>
          <Badge variant="outline">Multi-Pay: {workspace?.summary.many_to_one_count ?? 0}</Badge>
          <Badge variant="outline">
            Duplicates: {workspace?.summary.duplicate_bank_count ?? 0}
          </Badge>
        </div>

        <div className="flex flex-wrap gap-1">
          {(
            [
              ["all", "All"],
              ["matched", "Matched"],
              ["unmatched", "Unmatched"],
              ["partial", "Partial Payments"],
              ["many_to_one", "Multi-Pay"],
              ["duplicates", "Duplicates"],
            ] as const
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => setFilterMode(key)}
              className={cn(
                "rounded-md px-2.5 py-1 text-xs font-medium",
                filterMode === key
                  ? "bg-slate-900 text-white"
                  : "bg-slate-100 text-slate-700 hover:bg-slate-200",
              )}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {/* Two-panel Manual & Inspection Interface (Unmatched / Remaining Rows Only) */}
      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader className="pb-3">
            <CardTitle className="text-base">
              Left Panel: Unmatched Bank Transactions ({bankTxns.length})
            </CardTitle>
            <CardDescription>
              {workspace?.statement
                ? `${workspace.statement.filename} (${workspace.statement.file_format.toUpperCase()}) • Matched rows are shown below`
                : "Upload XLSX, CSV, or extractable PDF statement"}
            </CardDescription>
            <Input
              value={bankSearch}
              onChange={(e) => setBankSearch(e.target.value)}
              placeholder="Search narration, UTR, party, amount..."
              className="mt-2 h-8 text-xs"
            />
          </CardHeader>
          <CardContent className="max-h-96 space-y-2 overflow-y-auto">
            {bankTxns.map((txn) => {
              const checked = selectedBankIds.includes(txn.id);
              return (
                <label
                  key={txn.id}
                  className={cn(
                    "flex cursor-pointer items-start gap-2.5 rounded-md border p-2.5 text-xs transition-colors",
                    checked ? "border-slate-900 bg-slate-50" : "border-slate-200 hover:bg-slate-50",
                  )}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    disabled={txn.is_duplicate}
                    onChange={() => toggleId(txn.id, selectedBankIds, setSelectedBankIds)}
                    className="mt-0.5 h-4 w-4 rounded border-slate-300"
                  />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-slate-900">
                        #{txn.row_number} • {txn.txn_date}
                      </span>
                      <div className="flex items-center gap-1.5">
                        <Badge variant={txn.direction === "credit" ? "success" : "warning"}>
                          {txn.direction.toUpperCase()} {txn.amount}
                        </Badge>
                        <Badge variant="outline">{txn.reconciliation_status}</Badge>
                      </div>
                    </div>
                    <p className="mt-1 truncate text-slate-700">{txn.description}</p>
                    <p className="mt-0.5 text-[11px] text-slate-500">
                      {txn.utr_number ? `UTR: ${txn.utr_number} • ` : ""}
                      {txn.invoice_reference ? `Inv: ${txn.invoice_reference} • ` : ""}
                      {txn.extracted_party_name ?? ""}
                    </p>
                  </div>
                </label>
              );
            })}
            {bankTxns.length === 0 ? (
              <p className="text-xs text-slate-500">
                No unmatched bank transactions remaining. Matched rows are listed below.
              </p>
            ) : null}
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-3">
            <CardTitle className="text-base">
              Right Panel: Unmatched Tally Entries ({acctEntries.length})
            </CardTitle>
            <CardDescription>
              Remaining invoices, bills, payment vouchers, and receipts synced from Tally
            </CardDescription>
            <Input
              value={entrySearch}
              onChange={(e) => setEntrySearch(e.target.value)}
              placeholder="Search party, voucher #, ref, amount..."
              className="mt-2 h-8 text-xs"
            />
          </CardHeader>
          <CardContent className="max-h-96 space-y-2 overflow-y-auto">
            {acctEntries.map((entry) => {
              const checked = selectedEntryIds.includes(entry.id);
              return (
                <label
                  key={entry.id}
                  className={cn(
                    "flex cursor-pointer items-start gap-2.5 rounded-md border p-2.5 text-xs transition-colors",
                    checked ? "border-slate-900 bg-slate-50" : "border-slate-200 hover:bg-slate-50",
                  )}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={() => toggleId(entry.id, selectedEntryIds, setSelectedEntryIds)}
                    className="mt-0.5 h-4 w-4 rounded border-slate-300"
                  />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-slate-900">
                        {entry.voucher_number ?? entry.reference_number ?? entry.source_kind} •{" "}
                        {entry.entry_date}
                      </span>
                      <div className="flex items-center gap-1.5">
                        <Badge
                          variant={entry.expected_direction === "credit" ? "success" : "warning"}
                        >
                          {entry.expected_direction.toUpperCase()} {entry.amount}
                        </Badge>
                        <Badge variant="outline">{entry.reconciliation_status}</Badge>
                      </div>
                    </div>
                    <p className="mt-1 font-medium text-slate-700">
                      {entry.party_name ?? "Unspecified Party"} ({entry.source_kind})
                    </p>
                    {entry.narration ? (
                      <p className="mt-0.5 truncate text-[11px] text-slate-500">
                        {entry.narration}
                      </p>
                    ) : null}
                  </div>
                </label>
              );
            })}
            {acctEntries.length === 0 ? (
              <p className="text-xs text-slate-500">
                No unmatched Tally entries remaining (or click Sync Tally Entries to fetch new
                vouchers &amp; bills).
              </p>
            ) : null}
          </CardContent>
        </Card>
      </div>

      {/* Manual Matching Control Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-200 bg-slate-50 px-4 py-3 text-xs">
        <div className="flex items-center gap-3 text-slate-700">
          <ArrowLeftRight className="h-4 w-4 text-slate-900" />
          <span>
            Selected Bank: <strong>{selectedBankIds.length}</strong> ({selectedBankTotal.toFixed(2)}
            ) ↔ Selected Tally: <strong>{selectedEntryIds.length}</strong> (
            {selectedEntryTotal.toFixed(2)}) • Difference:{" "}
            <strong>{(selectedBankTotal - selectedEntryTotal).toFixed(2)}</strong>
          </span>
        </div>
        <Button
          size="sm"
          disabled={
            selectedBankIds.length === 0 ||
            selectedEntryIds.length === 0 ||
            manualMatchMutation.isPending
          }
          onClick={() => manualMatchMutation.mutate()}
        >
          <Link2 className="mr-1.5 h-3.5 w-3.5" />
          Match Selected Manually
        </Button>
      </div>

      {/* Match Suggestions & Settlement Approval Queue */}
      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <CardTitle className="flex items-center gap-2 text-base">
                <FileText className="h-4 w-4" />
                Matched Rows &amp; Settlement Vouchers ({matches.length})
              </CardTitle>
              <CardDescription>
                Side-by-side comparison of auto-matched and manually matched Bank ↔ Tally rows
              </CardDescription>
            </div>
            <div className="flex flex-wrap gap-1">
              {(
                [
                  ["all", `All (${allMatches.length})`],
                  ["automatic", `Auto-Matched (${autoMatchCount})`],
                  ["manual", `Manual (${manualMatchCount})`],
                ] as const
              ).map(([mode, label]) => (
                <button
                  key={mode}
                  type="button"
                  onClick={() => setMatchModeFilter(mode)}
                  className={cn(
                    "rounded-md px-2.5 py-1 text-xs font-medium",
                    matchModeFilter === mode
                      ? "bg-slate-900 text-white"
                      : "bg-slate-100 text-slate-700 hover:bg-slate-200",
                  )}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>
        </CardHeader>
        <CardContent className="space-y-3">
          {matches.map((m) => (
            <div
              key={m.id}
              className={cn(
                "space-y-3 rounded-lg border p-3.5 text-xs",
                m.match_mode === "automatic"
                  ? "border-indigo-200 bg-indigo-50/20"
                  : "border-slate-200 bg-white",
              )}
            >
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="space-y-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    {m.match_mode === "automatic" ? (
                      <Badge
                        variant="outline"
                        className="border-indigo-300 bg-indigo-50 text-indigo-700"
                      >
                        <Sparkles className="mr-1 h-3 w-3" />
                        Auto-Matched
                      </Badge>
                    ) : (
                      <Badge variant="outline">Manual Match</Badge>
                    )}
                    <Badge variant="default">{m.match_type}</Badge>
                    <Badge
                      variant={
                        m.status === "posted" || m.status === "accepted" ? "success" : "warning"
                      }
                    >
                      {m.status}
                    </Badge>
                    <Badge variant="outline">
                      Confidence: {Math.round(m.confidence_score * 100)}%
                    </Badge>
                    {m.is_partial_payment ? <Badge variant="warning">Partial Payment</Badge> : null}
                    {m.explanation.ledger_creation_status === "creating_ledgers" ? (
                      <Badge variant="warning">Creating Tally Ledgers...</Badge>
                    ) : null}
                    {m.explanation.ledger_creation_status === "failed" ? (
                      <Badge variant="outline" className="border-rose-200 bg-rose-50 text-rose-700">
                        Ledger Creation Failed
                      </Badge>
                    ) : null}
                  </div>
                  <p className="text-sm font-medium text-slate-900">
                    {m.explanation.summary ?? "Matched reconciliation group"}
                  </p>
                  {m.explanation.ledger_creation_status === "failed" &&
                  m.explanation.ledger_creation_error ? (
                    <p className="text-rose-600">
                      Ledger creation error: {m.explanation.ledger_creation_error}
                    </p>
                  ) : null}
                </div>

                <div className="flex flex-wrap gap-2">
                  {m.status === "suggested" ? (
                    <>
                      <Button
                        size="sm"
                        onClick={() =>
                          matchActionMutation.mutate({ matchId: m.id, action: "accept" })
                        }
                      >
                        <CheckCircle2 className="mr-1 h-3.5 w-3.5" />
                        Accept
                      </Button>
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() =>
                          matchActionMutation.mutate({ matchId: m.id, action: "reject" })
                        }
                      >
                        <XCircle className="mr-1 h-3.5 w-3.5" />
                        Reject
                      </Button>
                    </>
                  ) : null}
                  {m.status === "accepted" ? (
                    <>
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={
                          matchActionMutation.isPending ||
                          m.explanation.ledger_creation_status === "creating_ledgers"
                        }
                        onClick={() =>
                          matchActionMutation.mutate({
                            matchId: m.id,
                            action: "create-missing-ledgers",
                          })
                        }
                      >
                        <PlusCircle className="mr-1 h-3.5 w-3.5" />
                        {m.explanation.ledger_creation_status === "creating_ledgers"
                          ? "Creating Ledgers..."
                          : "Create Missing Ledgers in Tally"}
                      </Button>
                      <Button
                        size="sm"
                        onClick={() =>
                          matchActionMutation.mutate({
                            matchId: m.id,
                            action: "prepare-settlement",
                          })
                        }
                      >
                        <ShieldCheck className="mr-1 h-3.5 w-3.5" />
                        Prepare Settlement Voucher
                      </Button>
                    </>
                  ) : null}
                  {m.status === "pending_reviewer" ? (
                    <Button
                      size="sm"
                      onClick={() =>
                        matchActionMutation.mutate({ matchId: m.id, action: "reviewer-approve" })
                      }
                    >
                      Reviewer Approve
                    </Button>
                  ) : null}
                  {m.status === "pending_checker" ? (
                    <Button
                      size="sm"
                      onClick={() =>
                        matchActionMutation.mutate({ matchId: m.id, action: "checker-approve" })
                      }
                    >
                      Checker Approve &amp; Post
                    </Button>
                  ) : null}
                  {m.tally_voucher_id && m.status === "approved" ? (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() =>
                        matchActionMutation.mutate({ matchId: m.id, action: "sync-posting" })
                      }
                    >
                      Sync Posting
                    </Button>
                  ) : null}
                </div>
              </div>

              {/* Side-by-side Bank vs Tally Row Breakdown */}
              <div className="grid gap-2.5 md:grid-cols-2">
                <div className="space-y-1.5 rounded-md border border-slate-200 bg-white p-2.5">
                  <p className="text-[11px] font-semibold tracking-wide text-slate-500 uppercase">
                    Bank Statement Row{m.bank_transactions.length > 1 ? "s" : ""} (
                    {m.bank_transactions.length})
                  </p>
                  {m.bank_transactions.map((txn) => (
                    <div
                      key={txn.id}
                      className="rounded border border-slate-100 bg-slate-50/70 p-2"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-semibold text-slate-900">
                          Row #{txn.row_number} • {txn.txn_date}
                        </span>
                        <Badge variant={txn.direction === "credit" ? "success" : "warning"}>
                          {txn.direction.toUpperCase()} {txn.amount}
                        </Badge>
                      </div>
                      <p className="mt-1 text-slate-700">{txn.description}</p>
                      {(txn.utr_number || txn.invoice_reference || txn.extracted_party_name) && (
                        <p className="mt-0.5 text-[11px] text-slate-500">
                          {txn.utr_number ? `UTR: ${txn.utr_number} • ` : ""}
                          {txn.invoice_reference ? `Inv: ${txn.invoice_reference} • ` : ""}
                          {txn.extracted_party_name ?? ""}
                        </p>
                      )}
                    </div>
                  ))}
                </div>

                <div className="space-y-1.5 rounded-md border border-slate-200 bg-white p-2.5">
                  <p className="text-[11px] font-semibold tracking-wide text-slate-500 uppercase">
                    {m.accounting_entries.length === 1
                      ? "Matched Tally Entry"
                      : "Matched Tally Entries"}{" "}
                    ({m.accounting_entries.length})
                  </p>
                  {m.accounting_entries.map((entry) => (
                    <div
                      key={entry.id}
                      className="rounded border border-slate-100 bg-slate-50/70 p-2"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-semibold text-slate-900">
                          {entry.voucher_number ?? entry.reference_number ?? entry.source_kind} •{" "}
                          {entry.entry_date}
                        </span>
                        <Badge
                          variant={entry.expected_direction === "credit" ? "success" : "warning"}
                        >
                          {entry.expected_direction.toUpperCase()} {entry.amount}
                        </Badge>
                      </div>
                      <p className="mt-1 font-medium text-slate-800">
                        {entry.party_name ?? "Unspecified Party"} ({entry.source_kind})
                      </p>
                      {entry.narration ? (
                        <p className="mt-0.5 text-[11px] text-slate-500">{entry.narration}</p>
                      ) : null}
                    </div>
                  ))}
                </div>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-2">
                <p className="text-slate-600">
                  Bank Total: <strong>{m.bank_total_amount}</strong> • Tally Total:{" "}
                  <strong>{m.accounting_total_amount}</strong> • Amt Diff:{" "}
                  <strong>{m.amount_difference}</strong> • Date Diff:{" "}
                  <strong>{m.date_difference_days} day(s)</strong>
                </p>
                <div className="flex flex-wrap gap-1">
                  {(m.explanation.matched_signals ?? []).map((sig) => (
                    <Badge key={sig} variant="outline">
                      {sig}
                    </Badge>
                  ))}
                </div>
              </div>
            </div>
          ))}
          {matches.length === 0 ? (
            <p className="text-xs text-slate-500">
              No matches yet. Run Auto-Match or select rows across both panels to match manually.
            </p>
          ) : null}
        </CardContent>
      </Card>
    </div>
  );
}
