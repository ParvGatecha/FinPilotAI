"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  Mail,
  MessageSquare,
  PlusCircle,
  RefreshCw,
  Trash2,
  UploadCloud,
  XCircle,
} from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  ApiError,
  apiFetch,
  createMissingLedgersInTally,
  deleteDocumentRecord,
  type EmailMailboxConfigRecord,
  type EmailMailboxSyncResult,
  type IngestionChannelConfigRecord,
  type MissingLedgerSpec,
  type MissingStockItemSpec,
  retryFailedTallyPost,
  type TradeTransactionRecord,
  uploadTradeDocument,
} from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";
import { cn } from "@/lib/utils";

function buildProposedMissingStockItems(tx: TradeTransactionRecord): MissingStockItemSpec[] {
  const seen = new Set<string>();
  const items: MissingStockItemSpec[] = [];
  for (const st of tx.matched_stock_items ?? []) {
    const name = st.description?.trim();
    if (!name || st.matched_stock_item || seen.has(name.toLowerCase())) {
      continue;
    }
    seen.add(name.toLowerCase());
    items.push({ name, unit: "Nos" });
  }
  return items;
}

function buildProposedMissingLedgers(tx: TradeTransactionRecord): MissingLedgerSpec[] {
  const isSalesSide =
    tx.original_document_type === "sales_invoice" || tx.original_document_type === "credit_note";
  const specs: MissingLedgerSpec[] = [];

  if (tx.party_match_status !== "matched" || !tx.matched_party_ledger) {
    specs.push({
      name: tx.party_name?.trim() || `Party ${tx.document_number ?? tx.id.slice(0, 8)}`,
      parent_name: isSalesSide ? "Sundry Debtors" : "Sundry Creditors",
      gstin: tx.party_gstin,
    });
  }
  if (!tx.suggested_base_ledger) {
    specs.push({
      name: isSalesSide ? "Sales Account" : "Purchase Account",
      parent_name: isSalesSide ? "Sales Accounts" : "Purchase Accounts",
    });
  }
  const existingTax = tx.suggested_tax_ledgers ?? {};
  if (Number(tx.cgst_amount) > 0 && !existingTax.cgst) {
    specs.push({
      name: isSalesSide ? "Output CGST" : "Input CGST",
      parent_name: "Duties & Taxes",
      tax_duty_head: "Central Tax",
    });
  }
  if (Number(tx.sgst_amount) > 0 && !existingTax.sgst) {
    specs.push({
      name: isSalesSide ? "Output SGST" : "Input SGST",
      parent_name: "Duties & Taxes",
      tax_duty_head: "State Tax",
    });
  }
  if (Number(tx.igst_amount) > 0 && !existingTax.igst) {
    specs.push({
      name: isSalesSide ? "Output IGST" : "Input IGST",
      parent_name: "Duties & Taxes",
      tax_duty_head: "Integrated Tax",
    });
  }
  return specs;
}

export function TradeAutomationWorkspace({ flowSide }: { flowSide: "sales" | "purchase" }) {
  const queryClient = useQueryClient();
  const { accessToken, activeOrganizationId } = useAuth();
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [confirmDeleteDocId, setConfirmDeleteDocId] = useState<string | null>(null);
  const [partyLedgerInput, setPartyLedgerInput] = useState("");
  const [baseLedgerInput, setBaseLedgerInput] = useState("");
  const [retryVoucherDate, setRetryVoucherDate] = useState("");
  const [emailInbox, setEmailInbox] = useState("invoices@company.finpilot.ai");
  const [whatsappPhoneId, setWhatsappPhoneId] = useState("wa-business-001");

  const txQuery = useQuery({
    queryKey: ["trade-transactions", activeOrganizationId, flowSide],
    queryFn: () =>
      apiFetch<TradeTransactionRecord[]>(`/api/v1/accounting/automation/transactions`, {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
    refetchInterval: (query) => {
      const items = query.state.data;
      const anyBusy = items?.some(
        (t) =>
          t.posting_result?.status === "creating_ledgers" ||
          t.posting_result?.status === "queued_for_tally",
      );
      return anyBusy ? 2500 : false;
    },
  });

  const channelsQuery = useQuery({
    queryKey: ["ingestion-channels", activeOrganizationId],
    queryFn: () =>
      apiFetch<IngestionChannelConfigRecord[]>("/api/v1/accounting/automation/channels", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const mailboxQuery = useQuery({
    queryKey: ["email-mailbox", activeOrganizationId],
    queryFn: () =>
      apiFetch<EmailMailboxConfigRecord | null>("/api/v1/accounting/automation/email-mailbox", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const filteredTx =
    txQuery.data?.filter((t) => t.flow_side === flowSide || t.flow_side === "compliance") ?? [];
  const activeTx = filteredTx.find((t) => t.id === selectedId) ?? filteredTx[0] ?? null;

  useEffect(() => {
    if (activeTx) {
      setSelectedId(activeTx.id);
      setPartyLedgerInput(activeTx.matched_party_ledger ?? "");
      setBaseLedgerInput(activeTx.suggested_base_ledger ?? "");
      setRetryVoucherDate(activeTx.document_date ?? "");
    }
  }, [activeTx]);

  const invalidateAll = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["trade-transactions", activeOrganizationId] }),
      queryClient.invalidateQueries({ queryKey: ["ingestion-channels", activeOrganizationId] }),
      queryClient.invalidateQueries({ queryKey: ["email-mailbox", activeOrganizationId] }),
      queryClient.invalidateQueries({ queryKey: ["documents", activeOrganizationId] }),
    ]);
  };

  const syncMailboxMutation = useMutation({
    mutationFn: () =>
      apiFetch<EmailMailboxSyncResult>("/api/v1/accounting/automation/email-mailbox/sync", {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    onSuccess: invalidateAll,
  });

  const uploadMutation = useMutation({
    mutationFn: (file: File) =>
      uploadTradeDocument(file, {
        token: accessToken ?? "",
        organizationId: activeOrganizationId ?? "",
      }),
    onSuccess: async (created) => {
      await invalidateAll();
      setSelectedId(created.id);
    },
  });

  const saveChannelMutation = useMutation({
    mutationFn: (channelType: "email" | "whatsapp_business") =>
      apiFetch<IngestionChannelConfigRecord>("/api/v1/accounting/automation/channels", {
        method: "PUT",
        token: accessToken,
        organizationId: activeOrganizationId,
        body:
          channelType === "email"
            ? { channel_type: "email", is_enabled: true, inbox_address: emailInbox }
            : {
                channel_type: "whatsapp_business",
                is_enabled: true,
                whatsapp_phone_number_id: whatsappPhoneId,
              },
      }),
    onSuccess: invalidateAll,
  });

  const mappingMutation = useMutation({
    mutationFn: () => {
      if (!activeTx) throw new Error("No transaction selected.");
      return apiFetch<TradeTransactionRecord>(
        `/api/v1/accounting/automation/transactions/${activeTx.id}/mapping`,
        {
          method: "PATCH",
          token: accessToken,
          organizationId: activeOrganizationId,
          body: {
            matched_party_ledger: partyLedgerInput,
            suggested_base_ledger: baseLedgerInput,
            suggested_tax_ledgers: activeTx.suggested_tax_ledgers,
          },
        },
      );
    },
    onSuccess: invalidateAll,
  });

  const reviewerMutation = useMutation({
    mutationFn: (id: string) =>
      apiFetch<TradeTransactionRecord>(
        `/api/v1/accounting/automation/transactions/${id}/reviewer-approve`,
        {
          method: "POST",
          token: accessToken,
          organizationId: activeOrganizationId,
          body: { comment: "Reviewed party & Tally ledger mapping" },
        },
      ),
    onSuccess: invalidateAll,
  });

  const checkerMutation = useMutation({
    mutationFn: (id: string) =>
      apiFetch<TradeTransactionRecord>(
        `/api/v1/accounting/automation/transactions/${id}/checker-approve`,
        {
          method: "POST",
          token: accessToken,
          organizationId: activeOrganizationId,
          body: { comment: "Approved and queued to Tally Prime" },
        },
      ),
    onSuccess: invalidateAll,
  });

  const rejectMutation = useMutation({
    mutationFn: (id: string) =>
      apiFetch<TradeTransactionRecord>(`/api/v1/accounting/automation/transactions/${id}/reject`, {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: { reason: "Rejected during sales/purchase automation review" },
      }),
    onSuccess: invalidateAll,
  });

  const syncPostingMutation = useMutation({
    mutationFn: (id: string) =>
      apiFetch<TradeTransactionRecord>(
        `/api/v1/accounting/automation/transactions/${id}/sync-posting-result`,
        {
          method: "POST",
          token: accessToken,
          organizationId: activeOrganizationId,
        },
      ),
    onSuccess: invalidateAll,
  });

  const deleteDocumentMutation = useMutation({
    mutationFn: (sourceDocumentId: string) =>
      deleteDocumentRecord(sourceDocumentId, {
        token: accessToken ?? "",
        organizationId: activeOrganizationId ?? "",
      }),
    onSuccess: async () => {
      setConfirmDeleteDocId(null);
      setSelectedId(null);
      await invalidateAll();
    },
  });

  const createLedgersMutation = useMutation({
    mutationFn: (tx: TradeTransactionRecord) =>
      createMissingLedgersInTally(tx.id, {
        token: accessToken ?? "",
        organizationId: activeOrganizationId ?? "",
        ledgers: buildProposedMissingLedgers(tx),
        stock_items: buildProposedMissingStockItems(tx),
      }),
    onSuccess: invalidateAll,
  });

  const retryPostMutation = useMutation({
    mutationFn: (tx: TradeTransactionRecord) =>
      retryFailedTallyPost(tx.id, {
        token: accessToken ?? "",
        organizationId: activeOrganizationId ?? "",
        voucher_date: retryVoucherDate.trim() || null,
      }),
    onSuccess: invalidateAll,
  });

  if (!accessToken || !activeOrganizationId) {
    return (
      <Card className="max-w-lg">
        <CardHeader>
          <CardTitle>Organization context required</CardTitle>
          <CardDescription>
            Sign in and select an organization to run {flowSide} automation.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <Link href="/login">
            <Button>Sign In</Button>
          </Link>
        </CardContent>
      </Card>
    );
  }

  const errorMessage =
    (uploadMutation.error instanceof ApiError && uploadMutation.error.message) ||
    (mappingMutation.error instanceof ApiError && mappingMutation.error.message) ||
    (reviewerMutation.error instanceof ApiError && reviewerMutation.error.message) ||
    (checkerMutation.error instanceof ApiError && checkerMutation.error.message) ||
    (rejectMutation.error instanceof ApiError && rejectMutation.error.message) ||
    (deleteDocumentMutation.error instanceof ApiError && deleteDocumentMutation.error.message) ||
    (createLedgersMutation.error instanceof ApiError && createLedgersMutation.error.message) ||
    (retryPostMutation.error instanceof ApiError && retryPostMutation.error.message) ||
    null;

  const proposedMissingLedgers = activeTx ? buildProposedMissingLedgers(activeTx) : [];
  const proposedMissingStockItems = activeTx ? buildProposedMissingStockItems(activeTx) : [];
  const hasMissingMasters =
    proposedMissingLedgers.length > 0 || proposedMissingStockItems.length > 0;

  const heading = flowSide === "sales" ? "Sales Automation" : "Purchase Automation";

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">{heading}</h1>
          <p className="mt-1 text-sm text-slate-600">
            Ingest invoices, orders, debit/credit notes, and E-way bills via Upload, Email, or
            WhatsApp Business → match Tally masters → Maker-Checker approve → post to Tally Prime.
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={invalidateAll}>
          <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
          Refresh
        </Button>
      </div>

      {/* Ingestion Bar + Channel Configuration */}
      <div className="grid gap-4 lg:grid-cols-3">
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-sm">
              <UploadCloud className="h-4 w-4" />
              Direct Upload
            </CardTitle>
            <CardDescription>PDF or image document</CardDescription>
          </CardHeader>
          <CardContent>
            <input
              ref={fileInputRef}
              type="file"
              accept=".pdf,.png,.jpg,.jpeg,.webp"
              className="hidden"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file) uploadMutation.mutate(file);
              }}
            />
            <Button
              className="w-full"
              onClick={() => fileInputRef.current?.click()}
              disabled={uploadMutation.isPending}
            >
              {uploadMutation.isPending ? "Running Automation Pipeline..." : "Upload Document"}
            </Button>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-sm">
              <Mail className="h-4 w-4" />
              Email Ingestion (Gmail Auto-Fetch)
            </CardTitle>
            <CardDescription>
              {mailboxQuery.data?.is_enabled
                ? `Connected: ${mailboxQuery.data.email_address} (${mailboxQuery.data.auto_poll_enabled ? "Auto-sync ON" : "Manual sync"})`
                : channelsQuery.data?.find((c) => c.channel_type === "email")?.is_enabled
                  ? "Enabled (Webhook)"
                  : "Not configured — set Gmail App Password in Integrations"}
            </CardDescription>
          </CardHeader>
          <CardContent className="flex flex-wrap items-center gap-2">
            {mailboxQuery.data?.is_enabled ? (
              <>
                <Button
                  size="sm"
                  onClick={() => syncMailboxMutation.mutate()}
                  disabled={syncMailboxMutation.isPending}
                >
                  <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
                  {syncMailboxMutation.isPending ? "Syncing..." : "Sync Gmail Now"}
                </Button>
                <Link href="/integrations">
                  <Button variant="outline" size="sm">
                    Settings
                  </Button>
                </Link>
              </>
            ) : (
              <>
                <Input
                  value={emailInbox}
                  onChange={(e) => setEmailInbox(e.target.value)}
                  className="flex-1"
                />
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => saveChannelMutation.mutate("email")}
                >
                  Enable
                </Button>
                <Link href="/integrations">
                  <Button variant="outline" size="sm">
                    Connect Gmail
                  </Button>
                </Link>
              </>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-sm">
              <MessageSquare className="h-4 w-4" />
              WhatsApp Business
            </CardTitle>
            <CardDescription>
              Status:{" "}
              {channelsQuery.data?.find((c) => c.channel_type === "whatsapp_business")?.is_enabled
                ? "Enabled"
                : "Not configured"}
            </CardDescription>
          </CardHeader>
          <CardContent className="flex gap-2">
            <Input value={whatsappPhoneId} onChange={(e) => setWhatsappPhoneId(e.target.value)} />
            <Button
              variant="outline"
              size="sm"
              onClick={() => saveChannelMutation.mutate("whatsapp_business")}
            >
              Enable
            </Button>
          </CardContent>
        </Card>
      </div>

      {errorMessage && (
        <div className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">
          {errorMessage}
        </div>
      )}

      {/* Queue + Inspector */}
      <div className="grid gap-6 lg:grid-cols-12">
        <Card className="lg:col-span-4">
          <CardHeader>
            <CardTitle>Transactions ({filteredTx.length})</CardTitle>
            <CardDescription>Preserves source document type &amp; interpretation</CardDescription>
          </CardHeader>
          <CardContent className="space-y-2">
            {filteredTx.map((tx) => (
              <button
                key={tx.id}
                type="button"
                onClick={() => {
                  setSelectedId(tx.id);
                  setConfirmDeleteDocId(null);
                }}
                className={cn(
                  "w-full rounded-lg border p-3 text-left text-xs transition-colors",
                  activeTx?.id === tx.id
                    ? "border-slate-900 bg-slate-900 text-white"
                    : "border-slate-200 bg-white text-slate-800 hover:bg-slate-50",
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold">
                    {tx.document_number ?? tx.original_document_type}
                  </span>
                  <span>₹{tx.total_amount}</span>
                </div>
                <p className="mt-1 truncate opacity-85">{tx.party_name ?? "Unknown party"}</p>
                <div className="mt-1.5 flex flex-wrap gap-1 opacity-90">
                  <span>{tx.original_document_type}</span>
                  <span>·</span>
                  <span>{tx.accounting_interpretation}</span>
                  <span>·</span>
                  <span>{tx.status}</span>
                </div>
              </button>
            ))}
          </CardContent>
        </Card>

        {activeTx ? (
          <Card className="lg:col-span-8">
            <CardHeader>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <CardTitle>
                    {activeTx.document_number ?? "Unnumbered Document"} ·{" "}
                    {activeTx.party_name ?? "Unknown Party"}
                  </CardTitle>
                  <CardDescription>
                    Channel: {activeTx.channel} · Source Type: {activeTx.original_document_type} ·
                    Interpretation: {activeTx.accounting_interpretation}
                  </CardDescription>
                </div>
                <Badge
                  variant={
                    activeTx.status === "posted" || activeTx.status === "order_recorded"
                      ? "success"
                      : activeTx.status === "needs_mapping" || activeTx.status === "failed"
                        ? "warning"
                        : "outline"
                  }
                >
                  {activeTx.status.toUpperCase()}
                </Badge>
              </div>
            </CardHeader>
            <CardContent className="space-y-4">
              {activeTx.validation_warnings.length > 0 && (
                <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
                  <p className="font-semibold">Validation &amp; Mapping Notices</p>
                  <ul className="mt-1 list-disc space-y-1 pl-5">
                    {activeTx.validation_warnings.map((w, i) => (
                      <li key={`${w.code}-${i}`}>
                        <strong>[{w.code}]</strong> {w.message}
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {activeTx.status !== "posted" &&
                activeTx.accounting_interpretation === "ledger_voucher" &&
                (hasMissingMasters ||
                  activeTx.posting_result?.status === "creating_ledgers" ||
                  activeTx.posting_result?.status === "ledger_creation_failed") && (
                  <div className="space-y-2 rounded-lg border border-blue-200 bg-blue-50 p-3 text-xs text-blue-950">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <p className="font-semibold">
                          Create Missing Masters Automatically in TallyPrime
                        </p>
                        <p className="mt-0.5 text-blue-900">
                          {activeTx.posting_result?.status === "creating_ledgers"
                            ? "Queued in Tally Agent — creating masters in your open TallyPrime company and re-syncing (polling automatically)..."
                            : "FinPilot can create these missing ledgers and stock items inside your active TallyPrime company and re-match automatically:"}
                        </p>
                      </div>
                      {hasMissingMasters && (
                        <Button
                          size="sm"
                          onClick={() => createLedgersMutation.mutate(activeTx)}
                          disabled={
                            createLedgersMutation.isPending ||
                            activeTx.posting_result?.status === "creating_ledgers"
                          }
                        >
                          <PlusCircle className="mr-1.5 h-3.5 w-3.5" />
                          {activeTx.posting_result?.status === "creating_ledgers"
                            ? "Creating in TallyPrime..."
                            : createLedgersMutation.isPending
                              ? "Queuing..."
                              : proposedMissingLedgers.length > 0 &&
                                  proposedMissingStockItems.length > 0
                                ? "Create Ledgers & Stock Items in Tally"
                                : proposedMissingLedgers.length > 0
                                  ? "Create Missing Ledgers in Tally"
                                  : "Create Missing Stock Items in Tally"}
                        </Button>
                      )}
                    </div>
                    {hasMissingMasters && (
                      <ul className="list-disc space-y-0.5 pl-5 text-blue-900">
                        {proposedMissingLedgers.map((spec) => (
                          <li key={`ledger-${spec.name}`}>
                            <strong>{spec.name}</strong> → Ledger ({spec.parent_name}
                            {spec.gstin ? `, GSTIN: ${spec.gstin}` : ""})
                          </li>
                        ))}
                        {proposedMissingStockItems.map((item) => (
                          <li key={`item-${item.name}`}>
                            <strong>{item.name}</strong> → Stock Item ({item.unit ?? "Nos"})
                          </li>
                        ))}
                      </ul>
                    )}
                    {activeTx.posting_result?.status === "ledger_creation_failed" && (
                      <p className="font-medium text-red-700">
                        Tally creation error:{" "}
                        {String(activeTx.posting_result.error ?? "Failed to create masters.")}
                      </p>
                    )}
                  </div>
                )}

              {activeTx.status === "failed" && (
                <div className="space-y-3 rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-950">
                  <div>
                    <p className="font-semibold">Tally Voucher Posting Failed</p>
                    <p className="mt-1 text-red-800">
                      {String(
                        activeTx.posting_result?.error ??
                          "The Tally Agent could not import this voucher into TallyPrime.",
                      )}
                    </p>
                    <p className="mt-1 text-red-700">
                      Tip: TallyPrime EDU (Educational Mode) only accepts voucher dates on the{" "}
                      <strong>1st, 2nd, or 31st</strong> of a month. You can adjust the Voucher Date
                      below and retry posting.
                    </p>
                  </div>
                  <div className="flex flex-wrap items-end gap-3">
                    <div className="space-y-1">
                      <Label className="text-xs text-red-900">Voucher Date (for Tally Retry)</Label>
                      <Input
                        type="date"
                        value={retryVoucherDate}
                        onChange={(e) => setRetryVoucherDate(e.target.value)}
                        className="h-8 w-44 bg-white text-xs"
                      />
                    </div>
                    <Button
                      size="sm"
                      onClick={() => retryPostMutation.mutate(activeTx)}
                      disabled={retryPostMutation.isPending}
                    >
                      <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
                      {retryPostMutation.isPending ? "Retrying..." : "Retry Post to Tally"}
                    </Button>
                  </div>
                </div>
              )}

              {/* Order Record or E-Way Bill Details */}
              {activeTx.order_record && (
                <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs">
                  <p className="font-semibold text-slate-800">
                    Non-Posting Order Record ({activeTx.order_record.order_type})
                  </p>
                  <p className="mt-1 text-slate-600">
                    Order #{activeTx.order_record.order_number} · Status:{" "}
                    {activeTx.order_record.status} · No financial voucher posted.
                  </p>
                </div>
              )}

              {activeTx.eway_bill && (
                <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs">
                  <p className="font-semibold text-slate-800">E-Way Bill Compliance Attachment</p>
                  <p className="mt-1 text-slate-600">
                    EWB: {activeTx.eway_bill.ewb_number} · Vehicle:{" "}
                    {activeTx.eway_bill.vehicle_no ?? "—"} · Link Status:{" "}
                    {activeTx.eway_bill.link_status} (Ref:{" "}
                    {activeTx.eway_bill.linked_invoice_number ?? "none"})
                  </p>
                </div>
              )}

              {/* Tally Ledger & Stock Matching */}
              {activeTx.accounting_interpretation === "ledger_voucher" && (
                <div className="grid gap-3 sm:grid-cols-2">
                  <div className="space-y-1">
                    <Label className="text-xs">
                      Matched Tally Party Ledger ({activeTx.party_match_status} ·{" "}
                      {Math.round(activeTx.party_match_confidence * 100)}%)
                    </Label>
                    <Input
                      value={partyLedgerInput}
                      onChange={(e) => setPartyLedgerInput(e.target.value)}
                      placeholder="Enter exact Tally party ledger"
                    />
                  </div>
                  <div className="space-y-1">
                    <Label className="text-xs">
                      Suggested Base Ledger ({activeTx.ledger_mapping_status})
                    </Label>
                    <Input
                      value={baseLedgerInput}
                      onChange={(e) => setBaseLedgerInput(e.target.value)}
                      placeholder="e.g. Sales Account / Purchase Account"
                    />
                  </div>
                </div>
              )}

              {activeTx.matched_stock_items.length > 0 && (
                <div className="rounded-md border border-slate-200 text-xs">
                  <table className="w-full text-left">
                    <thead className="bg-slate-50 text-slate-600">
                      <tr>
                        <th className="p-2">Extracted Line Item</th>
                        <th className="p-2">Matched Tally Stock Item</th>
                        <th className="p-2">Confidence</th>
                      </tr>
                    </thead>
                    <tbody>
                      {activeTx.matched_stock_items.map((st, idx) => (
                        <tr key={idx} className="border-t border-slate-100">
                          <td className="p-2">{st.description}</td>
                          <td className="p-2">{st.matched_stock_item ?? "Unmatched"}</td>
                          <td className="p-2">{Math.round(st.match_confidence * 100)}%</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}

              {/* Actions */}
              {activeTx.accounting_interpretation === "ledger_voucher" && (
                <div className="flex flex-wrap items-center gap-2 border-t border-slate-200 pt-3">
                  {activeTx.status === "needs_mapping" && (
                    <Button
                      variant="outline"
                      onClick={() => mappingMutation.mutate()}
                      disabled={mappingMutation.isPending}
                    >
                      Save Tally Ledger Mapping
                    </Button>
                  )}
                  {activeTx.status === "pending_reviewer" && (
                    <Button
                      onClick={() => reviewerMutation.mutate(activeTx.id)}
                      disabled={reviewerMutation.isPending}
                    >
                      <CheckCircle2 className="mr-1.5 h-4 w-4" />
                      Reviewer Approve
                    </Button>
                  )}
                  {activeTx.status === "pending_checker" && (
                    <Button
                      onClick={() => checkerMutation.mutate(activeTx.id)}
                      disabled={checkerMutation.isPending}
                    >
                      <CheckCircle2 className="mr-1.5 h-4 w-4" />
                      Checker Approve &amp; Post to Tally
                    </Button>
                  )}
                  {(activeTx.status === "pending_reviewer" ||
                    activeTx.status === "pending_checker") && (
                    <Button variant="outline" onClick={() => rejectMutation.mutate(activeTx.id)}>
                      <XCircle className="mr-1.5 h-4 w-4 text-red-600" />
                      Reject
                    </Button>
                  )}
                  {activeTx.status === "approved" && (
                    <Button
                      variant="outline"
                      onClick={() => syncPostingMutation.mutate(activeTx.id)}
                    >
                      Sync Tally Posting Result
                    </Button>
                  )}
                </div>
              )}

              {!["pending_checker", "approved", "posted"].includes(activeTx.status) && (
                <div className="flex flex-wrap items-center justify-end gap-2 border-t border-slate-100 pt-2">
                  {confirmDeleteDocId === activeTx.source_document_id ? (
                    <>
                      <Button
                        variant="outline"
                        size="sm"
                        className="border-red-300 bg-red-50 text-red-700 hover:bg-red-100"
                        onClick={() => deleteDocumentMutation.mutate(activeTx.source_document_id)}
                        disabled={deleteDocumentMutation.isPending}
                      >
                        <Trash2 className="mr-1.5 h-3.5 w-3.5" />
                        {deleteDocumentMutation.isPending ? "Deleting..." : "Confirm Delete"}
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => setConfirmDeleteDocId(null)}
                        disabled={deleteDocumentMutation.isPending}
                      >
                        Cancel
                      </Button>
                    </>
                  ) : (
                    <Button
                      variant="outline"
                      size="sm"
                      className="text-red-600 hover:border-red-200 hover:bg-red-50"
                      onClick={() => setConfirmDeleteDocId(activeTx.source_document_id)}
                      disabled={deleteDocumentMutation.isPending}
                    >
                      <Trash2 className="mr-1.5 h-3.5 w-3.5" />
                      Delete Document
                    </Button>
                  )}
                </div>
              )}
            </CardContent>
          </Card>
        ) : (
          <Card className="lg:col-span-8">
            <CardContent className="flex h-52 items-center justify-center text-sm text-slate-500">
              Upload a document or ingest via Email / WhatsApp Business to inspect party matching
              and Tally routing.
            </CardContent>
          </Card>
        )}
      </div>
    </div>
  );
}
