"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, ClipboardCheck, Clock, PackagePlus, RefreshCw, X } from "lucide-react";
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
  ApiError,
  createMaterialIndent,
  decideMaterialIndent,
  fetchMaterialIndents,
  type MaterialIndentItem,
} from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";

const indentSchema = z.object({
  order_number: z.string().trim().min(2, "Indent number is required (min 2 chars)").max(64),
  department: z.string().trim().min(2, "Department is required").max(150),
  required_by_date: z.string().min(10, "Required-by date is required"),
  item_description: z.string().trim().min(2, "Item description is required").max(250),
  unit: z.string().trim().min(1, "Unit is required").max(32),
  quantity: z
    .string()
    .refine((v) => Number.parseFloat(v) > 0, "Quantity must be greater than zero"),
  estimated_unit_price: z
    .string()
    .refine((v) => Number.parseFloat(v) >= 0, "Estimated price must be 0 or higher"),
});

type IndentFormValues = z.infer<typeof indentSchema>;

export function MaterialIndentWorkspace() {
  const queryClient = useQueryClient();
  const { accessToken, activeOrganizationId } = useAuth();
  const [statusError, setStatusError] = useState<string | null>(null);
  const [statusSuccess, setStatusSuccess] = useState<string | null>(null);

  const form = useForm<IndentFormValues>({
    resolver: zodResolver(indentSchema),
    defaultValues: {
      order_number: `MI-${new Date().getFullYear()}-001`,
      department: "Operations & Plant",
      required_by_date: new Date(Date.now() + 7 * 86_400_000).toISOString().slice(0, 10),
      item_description: "",
      unit: "Nos",
      quantity: "10",
      estimated_unit_price: "500",
    },
  });

  const indentsQuery = useQuery({
    queryKey: ["material-indents", activeOrganizationId],
    queryFn: () => {
      if (!accessToken || !activeOrganizationId) throw new Error("Auth required");
      return fetchMaterialIndents(accessToken, activeOrganizationId);
    },
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const createMutation = useMutation({
    mutationFn: (values: IndentFormValues) => {
      if (!accessToken || !activeOrganizationId) throw new Error("Auth required");
      return createMaterialIndent(accessToken, activeOrganizationId, values);
    },
    onSuccess: async (created) => {
      setStatusError(null);
      setStatusSuccess(`Material indent ${created.order_number} created and queued for review.`);
      form.reset({
        ...form.getValues(),
        order_number: `MI-${new Date().getFullYear()}-${String(Math.floor(Math.random() * 900 + 100))}`,
        item_description: "",
      });
      await queryClient.invalidateQueries({ queryKey: ["material-indents", activeOrganizationId] });
      await queryClient.invalidateQueries({ queryKey: ["unified-overview", activeOrganizationId] });
    },
    onError: (err) => {
      setStatusSuccess(null);
      setStatusError(err instanceof ApiError ? err.message : "Failed to create material indent.");
    },
  });

  const decisionMutation = useMutation({
    mutationFn: ({ id, approve }: { id: string; approve: boolean }) => {
      if (!accessToken || !activeOrganizationId) throw new Error("Auth required");
      return decideMaterialIndent(accessToken, activeOrganizationId, id, approve);
    },
    onSuccess: async (updated) => {
      setStatusError(null);
      setStatusSuccess(`Indent ${updated.order_number} marked ${updated.status}.`);
      await queryClient.invalidateQueries({ queryKey: ["material-indents", activeOrganizationId] });
      await queryClient.invalidateQueries({ queryKey: ["unified-overview", activeOrganizationId] });
    },
    onError: (err) => {
      setStatusSuccess(null);
      setStatusError(err instanceof ApiError ? err.message : "Failed to update indent decision.");
    },
  });

  const indents = indentsQuery.data ?? [];
  const pendingCount = indents.filter((i) => i.status === "pending_review").length;
  const approvedCount = indents.filter((i) => i.status === "approved").length;

  const columns: DataColumn<MaterialIndentItem>[] = [
    {
      key: "order_number",
      header: "Indent #",
      sortValue: (r) => r.order_number ?? "",
      render: (r) => (
        <div>
          <p className="font-semibold text-slate-900">{r.order_number ?? "—"}</p>
          <p className="text-[11px] text-slate-500">Req: {r.due_date ?? "—"}</p>
        </div>
      ),
    },
    {
      key: "department",
      header: "Department",
      sortValue: (r) => r.party_name ?? "",
      render: (r) => <span className="font-medium text-slate-800">{r.party_name ?? "—"}</span>,
    },
    {
      key: "items",
      header: "Line Item",
      render: (r) => {
        const first = r.line_items[0];
        if (!first) return "—";
        return (
          <div>
            <p className="font-medium text-slate-800">{String(first.description ?? "")}</p>
            <p className="text-[11px] text-slate-500">
              {String(first.quantity ?? "0")} {String(first.unit ?? "")} @ ₹
              {String(first.unit_price ?? "0")}
            </p>
          </div>
        );
      },
    },
    {
      key: "total_amount",
      header: "Est. Value",
      sortValue: (r) => Number.parseFloat(r.total_amount || "0"),
      className: "text-right",
      render: (r) => (
        <span className="font-semibold text-slate-900 tabular-nums">
          ₹
          {Number.parseFloat(r.total_amount || "0").toLocaleString("en-IN", {
            minimumFractionDigits: 2,
          })}
        </span>
      ),
    },
    {
      key: "status",
      header: "Status",
      sortValue: (r) => r.status,
      render: (r) => (
        <Badge
          variant={
            r.status === "approved"
              ? "success"
              : r.status === "pending_review"
                ? "warning"
                : "outline"
          }
          className="capitalize"
        >
          {r.status.replaceAll("_", " ")}
        </Badge>
      ),
    },
    {
      key: "actions",
      header: "Decision",
      className: "text-right",
      render: (r) =>
        r.status === "pending_review" ? (
          <div className="inline-flex gap-1.5">
            <Button
              size="sm"
              variant="outline"
              disabled={decisionMutation.isPending}
              onClick={() => decisionMutation.mutate({ id: r.id, approve: true })}
            >
              <Check className="mr-1 h-3 w-3 text-emerald-600" />
              Approve
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={decisionMutation.isPending}
              onClick={() => decisionMutation.mutate({ id: r.id, approve: false })}
            >
              <X className="mr-1 h-3 w-3 text-rose-600" />
              Reject
            </Button>
          </div>
        ) : (
          <span className="text-[11px] text-slate-500">Finalized</span>
        ),
    },
  ];

  return (
    <div className="space-y-6">
      <PageHeader
        title="Material Indent"
        description="Departmental material requisitions, cost estimation, and procurement approval workflow."
        actions={
          accessToken && activeOrganizationId ? (
            <Button
              size="sm"
              variant="outline"
              onClick={() => indentsQuery.refetch()}
              disabled={indentsQuery.isFetching}
            >
              <RefreshCw
                className={`mr-1.5 h-3.5 w-3.5 ${indentsQuery.isFetching ? "animate-spin" : ""}`}
              />
              Refresh
            </Button>
          ) : null
        }
      />

      {!accessToken || !activeOrganizationId ? (
        <StatePanel
          mode="empty"
          title="Sign in to manage material indents"
          description="Select an organization tenant to create requisitions and review approvals."
          action={<ActionLinkButton href="/login" label="Sign In" />}
        />
      ) : (
        <>
          <div className="grid gap-4 sm:grid-cols-3">
            <StatCard
              label="Total Requisitions"
              value={String(indents.length)}
              subtext="Organization-scoped material indents"
              icon={PackagePlus}
            />
            <StatCard
              label="Pending Review"
              value={String(pendingCount)}
              subtext="Awaiting manager or procurement approval"
              icon={Clock}
              tone={pendingCount > 0 ? "warning" : "success"}
            />
            <StatCard
              label="Approved for PO"
              value={String(approvedCount)}
              subtext="Cleared for purchase order conversion"
              icon={ClipboardCheck}
              tone="success"
            />
          </div>

          <div className="grid gap-6 lg:grid-cols-3">
            <Card>
              <CardHeader>
                <CardTitle>Raise Material Indent</CardTitle>
                <CardDescription>
                  All fields validated before submission to review queue
                </CardDescription>
              </CardHeader>
              <CardContent>
                <form
                  onSubmit={form.handleSubmit((values) => createMutation.mutate(values))}
                  className="space-y-3"
                >
                  <div>
                    <Label htmlFor="indent-number">Indent Number</Label>
                    <Input id="indent-number" {...form.register("order_number")} className="mt-1" />
                    {form.formState.errors.order_number && (
                      <p className="mt-1 text-xs text-rose-600">
                        {form.formState.errors.order_number.message}
                      </p>
                    )}
                  </div>

                  <div>
                    <Label htmlFor="indent-dept">Requesting Department</Label>
                    <Input id="indent-dept" {...form.register("department")} className="mt-1" />
                    {form.formState.errors.department && (
                      <p className="mt-1 text-xs text-rose-600">
                        {form.formState.errors.department.message}
                      </p>
                    )}
                  </div>

                  <div>
                    <Label htmlFor="indent-date">Required By Date</Label>
                    <Input
                      id="indent-date"
                      type="date"
                      {...form.register("required_by_date")}
                      className="mt-1"
                    />
                    {form.formState.errors.required_by_date && (
                      <p className="mt-1 text-xs text-rose-600">
                        {form.formState.errors.required_by_date.message}
                      </p>
                    )}
                  </div>

                  <div>
                    <Label htmlFor="indent-item">Material / Specification</Label>
                    <Input
                      id="indent-item"
                      placeholder="e.g. TMT Steel Bars 12mm Fe550D"
                      {...form.register("item_description")}
                      className="mt-1"
                    />
                    {form.formState.errors.item_description && (
                      <p className="mt-1 text-xs text-rose-600">
                        {form.formState.errors.item_description.message}
                      </p>
                    )}
                  </div>

                  <div className="grid grid-cols-3 gap-2">
                    <div>
                      <Label htmlFor="indent-qty">Qty</Label>
                      <Input
                        id="indent-qty"
                        type="number"
                        step="0.01"
                        {...form.register("quantity")}
                        className="mt-1"
                      />
                      {form.formState.errors.quantity && (
                        <p className="mt-1 text-xs text-rose-600">
                          {form.formState.errors.quantity.message}
                        </p>
                      )}
                    </div>
                    <div>
                      <Label htmlFor="indent-unit">Unit</Label>
                      <Input id="indent-unit" {...form.register("unit")} className="mt-1" />
                    </div>
                    <div>
                      <Label htmlFor="indent-price">Est. Rate</Label>
                      <Input
                        id="indent-price"
                        type="number"
                        step="0.01"
                        {...form.register("estimated_unit_price")}
                        className="mt-1"
                      />
                    </div>
                  </div>

                  {statusError && <p className="text-xs text-rose-600">{statusError}</p>}
                  {statusSuccess && <p className="text-xs text-emerald-600">{statusSuccess}</p>}

                  <Button type="submit" className="w-full" disabled={createMutation.isPending}>
                    {createMutation.isPending ? "Submitting..." : "Submit Material Indent"}
                  </Button>
                </form>
              </CardContent>
            </Card>

            <Card className="lg:col-span-2">
              <CardHeader>
                <CardTitle>Requisition Register</CardTitle>
                <CardDescription>
                  Search, filter by status, sort, and approve requisitions
                </CardDescription>
              </CardHeader>
              <CardContent>
                <DataTable
                  data={indents}
                  columns={columns}
                  rowKey={(r) => r.id}
                  searchValue={(r) =>
                    `${r.order_number ?? ""} ${r.party_name ?? ""} ${JSON.stringify(r.line_items)}`
                  }
                  searchPlaceholder="Search indent #, department, or item..."
                  filterValue={(r) => r.status}
                  filterOptions={[
                    { label: "Pending Review", value: "pending_review" },
                    { label: "Approved", value: "approved" },
                    { label: "Rejected", value: "rejected" },
                  ]}
                  defaultSortKey="order_number"
                  isLoading={indentsQuery.isLoading}
                  error={
                    indentsQuery.isError
                      ? indentsQuery.error instanceof ApiError
                        ? indentsQuery.error.message
                        : "Failed to load material indents."
                      : null
                  }
                  onRetry={() => indentsQuery.refetch()}
                  emptyTitle="No material indents raised yet"
                  emptyDescription="Create a requisition using the form on the left to initiate procurement approval."
                />
              </CardContent>
            </Card>
          </div>
        </>
      )}
    </div>
  );
}
