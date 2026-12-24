"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  FileText,
  Send,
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
  deleteDocumentRecord,
  type DocumentFieldEvidence,
  type DocumentRecord,
  type ExtractedDocumentData,
  fetchDocumentBlobUrl,
  routeDocumentToTradeAutomation,
  type TradeTransactionRecord,
  uploadDocumentFile,
} from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";
import { cn } from "@/lib/utils";

const DOCUMENT_TYPES = [
  "sales_invoice",
  "purchase_invoice",
  "purchase_order",
  "sales_order",
  "debit_note",
  "credit_note",
  "e_way_bill",
  "bank_statement",
  "work_order",
  "expense_receipt",
  "unknown",
] as const;

const ROUTEABLE_TRADE_TYPES = new Set<string>([
  "sales_invoice",
  "purchase_invoice",
  "sales_order",
  "purchase_order",
  "debit_note",
  "credit_note",
  "e_way_bill",
]);

function ConfidencePill({ evidence }: { evidence?: DocumentFieldEvidence }) {
  if (!evidence) return <Badge variant="outline">No evidence</Badge>;
  const pct = Math.round(evidence.confidence * 100);
  const variant = pct >= 85 ? "success" : pct >= 55 ? "warning" : "outline";
  return (
    <Badge variant={variant} title={evidence.snippet ?? evidence.reason ?? undefined}>
      {pct}% · {evidence.source}
    </Badge>
  );
}

export function DocumentProcessingWorkspace() {
  const queryClient = useQueryClient();
  const { accessToken, activeOrganizationId } = useAuth();
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [isDragging, setIsDragging] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [routedResult, setRoutedResult] = useState<{
    docId: string;
    tx: TradeTransactionRecord;
  } | null>(null);
  const [previewTab, setPreviewTab] = useState<"file" | "text">("file");
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [draftType, setDraftType] = useState<string>("sales_invoice");
  const [draftData, setDraftData] = useState<ExtractedDocumentData | null>(null);

  const docsQuery = useQuery({
    queryKey: ["documents", activeOrganizationId],
    queryFn: () =>
      apiFetch<DocumentRecord[]>("/api/v1/documents", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const activeDoc = docsQuery.data?.find((d) => d.id === selectedId) ?? docsQuery.data?.[0] ?? null;

  useEffect(() => {
    if (activeDoc) {
      setSelectedId(activeDoc.id);
      setDraftType(activeDoc.document_type);
      setDraftData(activeDoc.extracted_data ? structuredClone(activeDoc.extracted_data) : null);
    }
  }, [activeDoc]);

  useEffect(() => {
    let activeUrl: string | null = null;
    if (!activeDoc || !accessToken || !activeOrganizationId) {
      setPreviewUrl(null);
      return;
    }
    fetchDocumentBlobUrl(activeDoc.id, {
      token: accessToken,
      organizationId: activeOrganizationId,
    })
      .then((url) => {
        activeUrl = url;
        setPreviewUrl(url);
      })
      .catch(() => setPreviewUrl(null));

    return () => {
      if (activeUrl) URL.revokeObjectURL(activeUrl);
    };
  }, [activeDoc, accessToken, activeOrganizationId]);

  const uploadMutation = useMutation({
    mutationFn: (file: File) =>
      uploadDocumentFile(file, {
        token: accessToken ?? "",
        organizationId: activeOrganizationId ?? "",
      }),
    onSuccess: async (created) => {
      await queryClient.invalidateQueries({ queryKey: ["documents", activeOrganizationId] });
      setSelectedId(created.id);
    },
  });

  const reviewMutation = useMutation({
    mutationFn: () => {
      if (!activeDoc || !draftData) throw new Error("No document selected.");
      return apiFetch<DocumentRecord>(`/api/v1/documents/${activeDoc.id}/review`, {
        method: "PATCH",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: {
          document_type: draftType,
          extracted_data: draftData,
        },
      });
    },
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["documents", activeOrganizationId] });
    },
  });

  const approvalMutation = useMutation({
    mutationFn: (approve: boolean) => {
      if (!activeDoc) throw new Error("No document selected.");
      return apiFetch<DocumentRecord>(`/api/v1/documents/${activeDoc.id}/approval`, {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: { approve },
      });
    },
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["documents", activeOrganizationId] });
    },
  });

  const deleteMutation = useMutation({
    mutationFn: (documentId: string) =>
      deleteDocumentRecord(documentId, {
        token: accessToken ?? "",
        organizationId: activeOrganizationId ?? "",
      }),
    onSuccess: async (_res, deletedId) => {
      setConfirmDeleteId(null);
      if (routedResult?.docId === deletedId) {
        setRoutedResult(null);
      }
      if (selectedId === deletedId) {
        setSelectedId(null);
      }
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["documents", activeOrganizationId] }),
        queryClient.invalidateQueries({ queryKey: ["trade-transactions", activeOrganizationId] }),
      ]);
    },
  });

  const routeToTallyMutation = useMutation({
    mutationFn: (documentId: string) =>
      routeDocumentToTradeAutomation(documentId, {
        token: accessToken ?? "",
        organizationId: activeOrganizationId ?? "",
      }),
    onSuccess: async (tx, documentId) => {
      setRoutedResult({ docId: documentId, tx });
      await queryClient.invalidateQueries({
        queryKey: ["trade-transactions", activeOrganizationId],
      });
    },
  });

  if (!accessToken || !activeOrganizationId) {
    return (
      <Card className="max-w-lg">
        <CardHeader>
          <CardTitle>Organization context required</CardTitle>
          <CardDescription>
            Sign in and select an organization to upload and review financial documents.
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

  const handleFileSelected = (files: FileList | null) => {
    const file = files?.[0];
    if (file) uploadMutation.mutate(file);
  };

  const updateScalar = (field: keyof ExtractedDocumentData, value: string) => {
    if (!draftData) return;
    setDraftData({ ...draftData, [field]: value || null });
  };

  const updateParty = (party: "supplier" | "customer", name: string) => {
    if (!draftData) return;
    setDraftData({
      ...draftData,
      [party]: { ...draftData[party], name: name || null },
    });
  };

  const actionError =
    (uploadMutation.error instanceof ApiError && uploadMutation.error.message) ||
    (reviewMutation.error instanceof ApiError && reviewMutation.error.message) ||
    (approvalMutation.error instanceof ApiError && approvalMutation.error.message) ||
    (deleteMutation.error instanceof ApiError && deleteMutation.error.message) ||
    (routeToTallyMutation.error instanceof ApiError && routeToTallyMutation.error.message) ||
    null;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
            Document Intelligence Workspace
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Upload invoices, orders, notes, E-way bills, receipts, or bank statements for
            extraction, deterministic verification, and human approval.
          </p>
        </div>
      </div>

      {/* Drag-and-drop Upload Zone */}
      <div
        onDragOver={(e) => {
          e.preventDefault();
          setIsDragging(true);
        }}
        onDragLeave={() => setIsDragging(false)}
        onDrop={(e) => {
          e.preventDefault();
          setIsDragging(false);
          handleFileSelected(e.dataTransfer.files);
        }}
        onClick={() => fileInputRef.current?.click()}
        role="button"
        tabIndex={0}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") fileInputRef.current?.click();
        }}
        className={cn(
          "flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed bg-white p-6 text-center transition-colors",
          isDragging ? "border-slate-900 bg-slate-100" : "border-slate-300 hover:border-slate-500",
        )}
      >
        <input
          ref={fileInputRef}
          type="file"
          accept=".pdf,.png,.jpg,.jpeg,.webp,.tiff"
          className="hidden"
          onChange={(e) => handleFileSelected(e.target.files)}
        />
        <UploadCloud className="h-8 w-8 text-slate-600" />
        <p className="mt-2 text-sm font-medium text-slate-900">
          {uploadMutation.isPending
            ? "Processing document pipeline (PyMuPDF / OpenCV / OCR / Validation)..."
            : "Drag and drop a PDF or scanned image here, or click to browse"}
        </p>
        <p className="mt-1 text-xs text-slate-500">
          Supports PDF, PNG, JPEG, WEBP, TIFF up to 20 MB
        </p>
      </div>

      {actionError && (
        <div className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">
          {actionError}
        </div>
      )}

      {/* Queue + Split Review Workspace */}
      <div className="grid gap-6 lg:grid-cols-12">
        <Card className="lg:col-span-3">
          <CardHeader>
            <CardTitle>Document Queue</CardTitle>
            <CardDescription>{docsQuery.data?.length ?? 0} ingested document(s)</CardDescription>
          </CardHeader>
          <CardContent className="space-y-2">
            {docsQuery.data?.map((doc) => (
              <button
                key={doc.id}
                type="button"
                onClick={() => {
                  setSelectedId(doc.id);
                  setConfirmDeleteId(null);
                }}
                className={cn(
                  "w-full rounded-lg border p-3 text-left text-xs transition-colors",
                  activeDoc?.id === doc.id
                    ? "border-slate-900 bg-slate-900 text-white"
                    : "border-slate-200 bg-white text-slate-800 hover:bg-slate-50",
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate font-medium">{doc.filename}</span>
                  <span>{Math.round(doc.overall_confidence * 100)}%</span>
                </div>
                <div className="mt-1 flex flex-wrap items-center gap-1.5 opacity-85">
                  <span>{doc.document_type.replaceAll("_", " ")}</span>
                  <span>·</span>
                  <span>{doc.status}</span>
                  {doc.is_duplicate && <span>· DUPLICATE</span>}
                </div>
              </button>
            ))}
          </CardContent>
        </Card>

        {activeDoc && draftData ? (
          <>
            {/* Document Preview Pane */}
            <Card className="lg:col-span-4">
              <CardHeader>
                <div className="flex items-center justify-between">
                  <CardTitle className="flex items-center gap-2">
                    <FileText className="h-4 w-4" />
                    Preview
                  </CardTitle>
                  <div className="flex gap-1">
                    <Button
                      size="sm"
                      variant={previewTab === "file" ? "default" : "outline"}
                      onClick={() => setPreviewTab("file")}
                    >
                      Document
                    </Button>
                    <Button
                      size="sm"
                      variant={previewTab === "text" ? "default" : "outline"}
                      onClick={() => setPreviewTab("text")}
                    >
                      Extracted Text
                    </Button>
                  </div>
                </div>
                <CardDescription>
                  {activeDoc.page_count} page(s) ·{" "}
                  {activeDoc.ocr_used ? "OCR fallback" : "PyMuPDF text"}
                </CardDescription>
              </CardHeader>
              <CardContent>
                {previewTab === "file" ? (
                  previewUrl ? (
                    activeDoc.content_type === "application/pdf" ? (
                      <iframe
                        title="Document PDF Preview"
                        src={previewUrl}
                        className="h-[520px] w-full rounded-md border border-slate-200"
                      />
                    ) : (
                      // eslint-disable-next-line @next/next/no-img-element
                      <img
                        src={previewUrl}
                        alt={activeDoc.filename}
                        className="max-h-[520px] w-full rounded-md border border-slate-200 object-contain"
                      />
                    )
                  ) : (
                    <p className="text-xs text-slate-500">Loading document preview...</p>
                  )
                ) : (
                  <pre className="max-h-[520px] overflow-auto rounded-md bg-slate-900 p-3 text-xs whitespace-pre-wrap text-slate-100">
                    {activeDoc.extracted_text || "No text extracted."}
                  </pre>
                )}
              </CardContent>
            </Card>

            {/* Editable Fields, Validation & Approval Pane */}
            <Card className="lg:col-span-5">
              <CardHeader>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <CardTitle>Structured Extraction &amp; Review</CardTitle>
                    <CardDescription>
                      Stage: {activeDoc.pipeline_stage} · Confidence:{" "}
                      {Math.round(activeDoc.overall_confidence * 100)}%
                    </CardDescription>
                  </div>
                  <Badge
                    variant={
                      activeDoc.status === "approved"
                        ? "success"
                        : activeDoc.status === "needs_review" || activeDoc.status === "rejected"
                          ? "warning"
                          : "outline"
                    }
                  >
                    {activeDoc.status.toUpperCase()}
                  </Badge>
                </div>
              </CardHeader>
              <CardContent className="space-y-4">
                {/* Validation Errors */}
                {activeDoc.validation_errors.length > 0 && (
                  <div className="space-y-1.5 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
                    <p className="flex items-center gap-1.5 font-semibold">
                      <AlertTriangle className="h-4 w-4" />
                      Validation Issues ({activeDoc.validation_errors.length})
                    </p>
                    <ul className="list-disc space-y-1 pl-5">
                      {activeDoc.validation_errors.map((err, idx) => (
                        <li key={`${err.code}-${idx}`}>
                          <strong>[{err.code}]</strong> {err.message}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                {/* Deterministic Totals Summary */}
                {activeDoc.computed_totals && (
                  <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs">
                    <p className="font-semibold text-slate-800">
                      Deterministic Arithmetic Check (Decimal)
                    </p>
                    <div className="mt-1 grid grid-cols-2 gap-1 text-slate-600">
                      <span>Taxable Sum: {activeDoc.computed_totals.line_taxable_sum}</span>
                      <span>Tax Sum: {activeDoc.computed_totals.total_tax_amount}</span>
                      <span>Computed Total: {activeDoc.computed_totals.computed_total}</span>
                      <span>
                        Printed Total: {activeDoc.computed_totals.extracted_total ?? "null"}
                      </span>
                    </div>
                  </div>
                )}

                {/* Editable Header Fields */}
                <div className="grid gap-3 sm:grid-cols-2">
                  <div className="space-y-1 sm:col-span-2">
                    <div className="flex items-center justify-between">
                      <Label>Document Type</Label>
                      <Badge variant="outline">
                        {Math.round(activeDoc.classification_confidence * 100)}% classifier
                      </Badge>
                    </div>
                    <select
                      value={draftType}
                      onChange={(e) => setDraftType(e.target.value)}
                      className="h-9 w-full rounded-md border border-slate-200 bg-white px-3 text-sm"
                    >
                      {DOCUMENT_TYPES.map((t) => (
                        <option key={t} value={t}>
                          {t}
                        </option>
                      ))}
                    </select>
                  </div>

                  {(
                    [
                      ["document_number", "Document Number"],
                      ["document_date", "Document Date (YYYY-MM-DD)"],
                      ["gstin", "GSTIN"],
                      ["pan", "PAN"],
                      ["due_date", "Due Date"],
                      ["payment_terms", "Payment Terms"],
                      ["taxable_amount", "Taxable Amount"],
                      ["cgst_amount", "CGST"],
                      ["sgst_amount", "SGST"],
                      ["igst_amount", "IGST"],
                      ["total_amount", "Total Amount"],
                    ] as const
                  ).map(([key, label]) => (
                    <div key={key} className="space-y-1">
                      <div className="flex items-center justify-between gap-1">
                        <Label htmlFor={`field-${key}`} className="text-xs">
                          {label}
                        </Label>
                        <ConfidencePill evidence={activeDoc.field_evidence?.[key]} />
                      </div>
                      <Input
                        id={`field-${key}`}
                        value={(draftData[key] as string | null) ?? ""}
                        onChange={(e) => updateScalar(key, e.target.value)}
                      />
                    </div>
                  ))}

                  <div className="space-y-1">
                    <div className="flex items-center justify-between gap-1">
                      <Label className="text-xs">Supplier Name</Label>
                      <ConfidencePill evidence={activeDoc.field_evidence?.["supplier.name"]} />
                    </div>
                    <Input
                      value={draftData.supplier?.name ?? ""}
                      onChange={(e) => updateParty("supplier", e.target.value)}
                    />
                  </div>

                  <div className="space-y-1">
                    <div className="flex items-center justify-between gap-1">
                      <Label className="text-xs">Customer Name</Label>
                      <ConfidencePill evidence={activeDoc.field_evidence?.["customer.name"]} />
                    </div>
                    <Input
                      value={draftData.customer?.name ?? ""}
                      onChange={(e) => updateParty("customer", e.target.value)}
                    />
                  </div>

                  <div className="space-y-1 sm:col-span-2">
                    <Label className="text-xs">Billing Address</Label>
                    <Input
                      value={draftData.billing_address ?? ""}
                      onChange={(e) => updateScalar("billing_address", e.target.value)}
                    />
                  </div>

                  <div className="space-y-1 sm:col-span-2">
                    <Label className="text-xs">Shipping Address</Label>
                    <Input
                      value={draftData.shipping_address ?? ""}
                      onChange={(e) => updateScalar("shipping_address", e.target.value)}
                    />
                  </div>
                </div>

                {/* Line Items Table */}
                {draftData.line_items.length > 0 && (
                  <div className="space-y-1.5">
                    <Label className="text-xs">
                      Extracted Line Items ({draftData.line_items.length})
                    </Label>
                    <div className="max-h-36 overflow-auto rounded-md border border-slate-200 text-xs">
                      <table className="w-full text-left">
                        <thead className="bg-slate-50 text-slate-600">
                          <tr>
                            <th className="p-2">Item</th>
                            <th className="p-2">HSN</th>
                            <th className="p-2">Qty</th>
                            <th className="p-2">Rate</th>
                            <th className="p-2">Taxable</th>
                          </tr>
                        </thead>
                        <tbody>
                          {draftData.line_items.map((item, idx) => (
                            <tr key={idx} className="border-t border-slate-100">
                              <td className="p-2">{item.description}</td>
                              <td className="p-2">{item.hsn_sac ?? "—"}</td>
                              <td className="p-2">{item.quantity ?? "—"}</td>
                              <td className="p-2">{item.unit_price ?? "—"}</td>
                              <td className="p-2">{item.taxable_amount ?? "—"}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}

                {/* Human Correction & Approval Actions */}
                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 pt-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <Button
                      variant="outline"
                      onClick={() => reviewMutation.mutate()}
                      disabled={reviewMutation.isPending || activeDoc.status === "approved"}
                    >
                      {reviewMutation.isPending ? "Saving..." : "Save Corrections"}
                    </Button>
                    {confirmDeleteId === activeDoc.id ? (
                      <div className="flex items-center gap-1.5">
                        <Button
                          variant="outline"
                          className="border-red-300 bg-red-50 text-red-700 hover:bg-red-100"
                          onClick={() => deleteMutation.mutate(activeDoc.id)}
                          disabled={deleteMutation.isPending}
                        >
                          <Trash2 className="mr-1.5 h-4 w-4" />
                          {deleteMutation.isPending ? "Deleting..." : "Confirm Delete"}
                        </Button>
                        <Button
                          variant="ghost"
                          size="sm"
                          onClick={() => setConfirmDeleteId(null)}
                          disabled={deleteMutation.isPending}
                        >
                          Cancel
                        </Button>
                      </div>
                    ) : (
                      <Button
                        variant="outline"
                        className="text-red-600 hover:border-red-200 hover:bg-red-50"
                        onClick={() => setConfirmDeleteId(activeDoc.id)}
                        disabled={deleteMutation.isPending || activeDoc.status === "approved"}
                        title={
                          activeDoc.status === "approved"
                            ? "Approved documents cannot be deleted"
                            : "Delete uploaded document"
                        }
                      >
                        <Trash2 className="mr-1.5 h-4 w-4" />
                        Delete
                      </Button>
                    )}
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <Button
                      variant="outline"
                      onClick={() => approvalMutation.mutate(false)}
                      disabled={approvalMutation.isPending}
                    >
                      <XCircle className="mr-1.5 h-4 w-4 text-red-600" />
                      Reject
                    </Button>
                    <Button
                      onClick={() => approvalMutation.mutate(true)}
                      disabled={approvalMutation.isPending || activeDoc.status === "approved"}
                    >
                      <CheckCircle2 className="mr-1.5 h-4 w-4" />
                      Approve
                    </Button>
                    {ROUTEABLE_TRADE_TYPES.has(activeDoc.document_type) &&
                      activeDoc.status !== "rejected" && (
                        <Button
                          variant="outline"
                          className="border-slate-900 text-slate-900 hover:bg-slate-100"
                          onClick={() => routeToTallyMutation.mutate(activeDoc.id)}
                          disabled={routeToTallyMutation.isPending}
                        >
                          <Send className="mr-1.5 h-4 w-4" />
                          {routeToTallyMutation.isPending
                            ? "Sending..."
                            : activeDoc.document_type === "purchase_invoice" ||
                                activeDoc.document_type === "purchase_order" ||
                                activeDoc.document_type === "debit_note"
                              ? "Send to Purchases / Tally"
                              : "Send to Sales / Tally"}
                        </Button>
                      )}
                  </div>
                </div>

                {routedResult?.docId === activeDoc.id && (
                  <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-900">
                    <div>
                      <p className="font-semibold">
                        Queued in {routedResult.tx.flow_side === "purchase" ? "Purchases" : "Sales"}{" "}
                        Automation (status: {routedResult.tx.status})
                      </p>
                      <p className="mt-0.5 text-emerald-800">
                        Complete ledger mapping (if prompted) and Reviewer → Checker approval to
                        post the voucher into TallyPrime.
                      </p>
                    </div>
                    <Link href={routedResult.tx.flow_side === "purchase" ? "/purchases" : "/sales"}>
                      <Button size="sm" variant="outline" className="border-emerald-300 bg-white">
                        Open in {routedResult.tx.flow_side === "purchase" ? "Purchases" : "Sales"}
                        <ArrowRight className="ml-1.5 h-3.5 w-3.5" />
                      </Button>
                    </Link>
                  </div>
                )}
              </CardContent>
            </Card>
          </>
        ) : (
          <Card className="lg:col-span-9">
            <CardContent className="flex h-64 items-center justify-center text-sm text-slate-500">
              Upload a document above to inspect extracted fields, confidence indicators, and
              deterministic validation results.
            </CardContent>
          </Card>
        )}
      </div>
    </div>
  );
}
