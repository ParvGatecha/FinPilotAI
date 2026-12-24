"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Bell,
  Camera,
  CheckCircle2,
  ClipboardCheck,
  FilePlus2,
  HardHat,
  ReceiptText,
  UploadCloud,
  Users,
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
  type ManagerWorkOrderOverview,
  type MemberRecord,
  uploadWorkOrderFile,
  uploadWorkOrderSitePhoto,
  type WorkOrderActivityRecord,
} from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";
import { cn } from "@/lib/utils";

export function WorkOrdersWorkspace() {
  const queryClient = useQueryClient();
  const { accessToken, activeOrganizationId, organizations } = useAuth();
  const woFileRef = useRef<HTMLInputElement | null>(null);

  const activeOrg = organizations.find((o) => o.organization_id === activeOrganizationId);
  const [viewMode, setViewMode] = useState<"manager" | "employee">(
    activeOrg?.role === "employee" ? "employee" : "manager",
  );
  const [selectedProjectId, setSelectedProjectId] = useState<string | null>(null);
  const [qtyEdits, setQtyEdits] = useState<Record<string, string>>({});
  const [remarkEdits, setRemarkEdits] = useState<Record<string, string>>({});
  const [reminderEmail, setReminderEmail] = useState("ap@customer.example");

  const overviewQuery = useQuery({
    queryKey: ["wo-overview", activeOrganizationId],
    queryFn: () =>
      apiFetch<ManagerWorkOrderOverview>("/api/v1/work-orders/overview", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const myTasksQuery = useQuery({
    queryKey: ["wo-my-tasks", activeOrganizationId],
    queryFn: () =>
      apiFetch<WorkOrderActivityRecord[]>("/api/v1/work-orders/my-tasks", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const membersQuery = useQuery({
    queryKey: ["org-members-wo", activeOrganizationId],
    queryFn: () =>
      apiFetch<MemberRecord[]>("/api/v1/users/members", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId && viewMode === "manager"),
  });

  const projects = overviewQuery.data?.projects ?? [];
  const activeProject = projects.find((p) => p.id === selectedProjectId) ?? projects[0] ?? null;

  useEffect(() => {
    if (activeProject && !selectedProjectId) {
      setSelectedProjectId(activeProject.id);
    }
  }, [activeProject, selectedProjectId]);

  const invalidateAll = async () => {
    await queryClient.invalidateQueries({ queryKey: ["wo-overview", activeOrganizationId] });
    await queryClient.invalidateQueries({ queryKey: ["wo-my-tasks", activeOrganizationId] });
  };

  const uploadWoMutation = useMutation({
    mutationFn: (file: File) =>
      uploadWorkOrderFile(file, {
        token: accessToken ?? "",
        organizationId: activeOrganizationId ?? "",
      }),
    onSuccess: async (created) => {
      setSelectedProjectId(created.id);
      await invalidateAll();
    },
  });

  const reviewSoMutation = useMutation({
    mutationFn: ({ projectId, approve }: { projectId: string; approve: boolean }) =>
      apiFetch(`/api/v1/work-orders/projects/${projectId}/review-sales-order`, {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: { approve, reason: approve ? undefined : "Scope requires correction" },
      }),
    onSuccess: invalidateAll,
  });

  const assignMutation = useMutation({
    mutationFn: ({ activityId, employeeId }: { activityId: string; employeeId: string }) =>
      apiFetch(`/api/v1/work-orders/activities/${activityId}/assign`, {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: { employee_user_id: employeeId },
      }),
    onSuccess: invalidateAll,
  });

  const remindTasksMutation = useMutation({
    mutationFn: (projectId: string) =>
      apiFetch(`/api/v1/work-orders/projects/${projectId}/reminders/pending`, {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: { include_upcoming: true },
      }),
    onSuccess: invalidateAll,
  });

  const progressMutation = useMutation({
    mutationFn: ({
      activityId,
      status,
      completedQuantity,
      remarks,
    }: {
      activityId: string;
      status?: string;
      completedQuantity?: string;
      remarks?: string;
    }) =>
      apiFetch(`/api/v1/work-orders/activities/${activityId}/progress`, {
        method: "PATCH",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: {
          status,
          completed_quantity: completedQuantity ? Number(completedQuantity) : undefined,
          remarks,
        },
      }),
    onSuccess: invalidateAll,
  });

  const photoMutation = useMutation({
    mutationFn: ({ activityId, file }: { activityId: string; file: File }) =>
      uploadWorkOrderSitePhoto(activityId, file, {
        token: accessToken ?? "",
        organizationId: activeOrganizationId ?? "",
        caption: "Site progress photo",
      }),
    onSuccess: invalidateAll,
  });

  const submitMeasurementMutation = useMutation({
    mutationFn: (projectId: string) =>
      apiFetch(`/api/v1/work-orders/projects/${projectId}/measurements`, {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: { gst_rate: 18 },
      }),
    onSuccess: invalidateAll,
  });

  const decideMeasurementMutation = useMutation({
    mutationFn: ({ measurementId, approve }: { measurementId: string; approve: boolean }) =>
      apiFetch(`/api/v1/work-orders/measurements/${measurementId}/decision`, {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: { approve, reason: approve ? undefined : "Re-verify site quantities" },
      }),
    onSuccess: invalidateAll,
  });

  const generateInvoiceMutation = useMutation({
    mutationFn: (measurementId: string) =>
      apiFetch(`/api/v1/work-orders/measurements/${measurementId}/generate-invoice`, {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: {},
      }),
    onSuccess: invalidateAll,
  });

  const billingActionMutation = useMutation({
    mutationFn: ({
      billingId,
      action,
    }: {
      billingId: string;
      action: "reviewer-approve" | "checker-approve" | "reject" | "schedule-reminder";
    }) =>
      apiFetch(`/api/v1/work-orders/billings/${billingId}/${action}`, {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body:
          action === "schedule-reminder"
            ? { channel: "email", recipient: reminderEmail, reminder_kind: "upcoming" }
            : {},
      }),
    onSuccess: invalidateAll,
  });

  const activeError =
    uploadWoMutation.error ??
    reviewSoMutation.error ??
    assignMutation.error ??
    progressMutation.error ??
    photoMutation.error ??
    submitMeasurementMutation.error ??
    decideMeasurementMutation.error ??
    generateInvoiceMutation.error ??
    billingActionMutation.error;

  const myTasks = myTasksQuery.data ?? [];
  const members = membersQuery.data ?? [];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
            Work Order to Billing
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Automate work-order extraction, Sales Order approval, activity execution, measurement
            revisions, sales invoicing, and customer receivables.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button
            size="sm"
            variant={viewMode === "manager" ? "default" : "outline"}
            onClick={() => setViewMode("manager")}
          >
            <Users className="mr-1.5 h-3.5 w-3.5" />
            Manager View
          </Button>
          <Button
            size="sm"
            variant={viewMode === "employee" ? "default" : "outline"}
            onClick={() => setViewMode("employee")}
          >
            <HardHat className="mr-1.5 h-3.5 w-3.5" />
            Mobile Employee View ({myTasks.length})
          </Button>
          {viewMode === "manager" ? (
            <>
              <input
                ref={woFileRef}
                type="file"
                accept=".pdf,.png,.jpg,.jpeg"
                className="hidden"
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  if (file) uploadWoMutation.mutate(file);
                  e.target.value = "";
                }}
              />
              <Button size="sm" onClick={() => woFileRef.current?.click()}>
                <UploadCloud className="mr-1.5 h-3.5 w-3.5" />
                Upload Work Order
              </Button>
            </>
          ) : null}
        </div>
      </div>

      {activeError instanceof ApiError ? (
        <div className="rounded-md border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          <strong>{activeError.code}:</strong> {activeError.message}
        </div>
      ) : null}

      {viewMode === "employee" ? (
        /* Mobile-First Touch-Friendly Employee Interface */
        <div className="mx-auto max-w-xl space-y-4">
          <Card>
            <CardHeader className="pb-3">
              <CardTitle className="text-lg">My Assigned Field Tasks</CardTitle>
              <CardDescription>
                Update site progress, quantities, remarks, and upload photos from mobile
              </CardDescription>
            </CardHeader>
          </Card>

          {myTasks.map((task) => (
            <Card key={task.id} className="border-slate-300 shadow-sm">
              <CardHeader className="pb-3">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <CardTitle className="text-base">{task.title}</CardTitle>
                    <CardDescription className="mt-1 text-xs">
                      Planned: {task.planned_quantity} {task.unit} • Due:{" "}
                      {task.due_date ?? "Not set"}
                    </CardDescription>
                  </div>
                  <Badge variant={task.status === "completed" ? "success" : "warning"}>
                    {task.status}
                  </Badge>
                </div>
              </CardHeader>
              <CardContent className="space-y-4 text-sm">
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div>
                    <Label className="text-xs">Completed Qty ({task.unit})</Label>
                    <Input
                      type="number"
                      step="0.01"
                      defaultValue={task.completed_quantity}
                      onChange={(e) =>
                        setQtyEdits((prev) => ({ ...prev, [task.id]: e.target.value }))
                      }
                      className="mt-1 h-11 text-base"
                    />
                  </div>
                  <div>
                    <Label className="text-xs">Site Remarks</Label>
                    <Input
                      defaultValue={task.remarks ?? ""}
                      placeholder="Progress or blocker notes"
                      onChange={(e) =>
                        setRemarkEdits((prev) => ({ ...prev, [task.id]: e.target.value }))
                      }
                      className="mt-1 h-11 text-sm"
                    />
                  </div>
                </div>

                <div className="grid grid-cols-3 gap-2">
                  <Button
                    className="h-11"
                    variant="outline"
                    onClick={() =>
                      progressMutation.mutate({
                        activityId: task.id,
                        status: "in_progress",
                        completedQuantity: qtyEdits[task.id],
                        remarks: remarkEdits[task.id],
                      })
                    }
                  >
                    In Progress
                  </Button>
                  <Button
                    className="h-11"
                    variant="outline"
                    onClick={() =>
                      progressMutation.mutate({
                        activityId: task.id,
                        status: "blocked",
                        remarks: remarkEdits[task.id],
                      })
                    }
                  >
                    Blocked
                  </Button>
                  <Button
                    className="h-11"
                    onClick={() =>
                      progressMutation.mutate({
                        activityId: task.id,
                        status: "completed",
                        completedQuantity: qtyEdits[task.id] ?? task.planned_quantity,
                        remarks: remarkEdits[task.id],
                      })
                    }
                  >
                    Complete
                  </Button>
                </div>

                <div className="flex items-center justify-between border-t border-slate-100 pt-3">
                  <span className="text-xs text-slate-600">
                    Site Photos: <strong>{task.photos.length}</strong>
                  </span>
                  <label className="inline-flex h-11 cursor-pointer items-center gap-2 rounded-md border border-slate-300 bg-white px-4 text-xs font-medium text-slate-900 hover:bg-slate-50">
                    <Camera className="h-4 w-4" />
                    Capture / Upload Photo
                    <input
                      type="file"
                      accept="image/*"
                      capture="environment"
                      className="hidden"
                      onChange={(e) => {
                        const file = e.target.files?.[0];
                        if (file) photoMutation.mutate({ activityId: task.id, file });
                        e.target.value = "";
                      }}
                    />
                  </label>
                </div>
              </CardContent>
            </Card>
          ))}
          {myTasks.length === 0 ? (
            <Card>
              <CardContent className="p-6 text-center text-sm text-slate-500">
                No tasks currently assigned to your user profile.
              </CardContent>
            </Card>
          ) : null}
        </div>
      ) : (
        /* Manager Interface */
        <div className="space-y-6">
          <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-6">
            {(
              [
                ["Projects", String(overviewQuery.data?.total_projects ?? 0)],
                ["SO Review Queue", String(overviewQuery.data?.pending_sales_order_reviews ?? 0)],
                ["Active Execution", String(overviewQuery.data?.active_projects ?? 0)],
                ["Pending Tasks", String(overviewQuery.data?.pending_activities ?? 0)],
                ["Pending Meas.", String(overviewQuery.data?.pending_measurements ?? 0)],
                ["Billed Total", overviewQuery.data?.billed_value_total ?? "0.00"],
              ] as const
            ).map(([k, v]) => (
              <Card key={k}>
                <CardHeader className="pb-2">
                  <CardDescription className="text-xs">{k}</CardDescription>
                  <CardTitle className="font-mono text-lg">{v}</CardTitle>
                </CardHeader>
              </Card>
            ))}
          </div>

          <div className="grid gap-4 lg:grid-cols-3">
            <Card>
              <CardHeader className="pb-3">
                <CardTitle className="text-base">Work Order Projects</CardTitle>
                <CardDescription>
                  Select a project to inspect execution &amp; billing
                </CardDescription>
              </CardHeader>
              <CardContent className="max-h-96 space-y-2 overflow-y-auto">
                {projects.map((p) => (
                  <button
                    key={p.id}
                    type="button"
                    onClick={() => setSelectedProjectId(p.id)}
                    className={cn(
                      "w-full rounded-md border p-3 text-left text-xs",
                      activeProject?.id === p.id
                        ? "border-slate-900 bg-slate-50"
                        : "border-slate-200 hover:bg-slate-50",
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-slate-900">{p.work_order_number}</span>
                      <Badge variant="outline">{p.status}</Badge>
                    </div>
                    <p className="mt-1 text-slate-600">{p.customer_name}</p>
                    <p className="mt-1 text-[11px] text-slate-500">
                      Value: {p.total_contract_value} • Progress: {p.completion_percentage}%
                    </p>
                  </button>
                ))}
                {projects.length === 0 ? (
                  <p className="text-xs text-slate-500">Upload a Work Order PDF to begin.</p>
                ) : null}
              </CardContent>
            </Card>

            {activeProject ? (
              <Card className="lg:col-span-2">
                <CardHeader>
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div>
                      <CardTitle className="flex items-center gap-2 text-lg">
                        {activeProject.work_order_number} — {activeProject.customer_name}
                        <Badge variant="outline">{activeProject.status}</Badge>
                      </CardTitle>
                      <CardDescription className="mt-1">
                        Scope: {activeProject.scope_of_work} • Progress:{" "}
                        {activeProject.completion_percentage}% • Terms:{" "}
                        {activeProject.payment_terms ?? "Net 30"}
                      </CardDescription>
                    </div>
                    <div className="flex flex-wrap gap-2">
                      {activeProject.status === "pending_sales_order_review" ? (
                        <>
                          <Button
                            size="sm"
                            onClick={() =>
                              reviewSoMutation.mutate({
                                projectId: activeProject.id,
                                approve: true,
                              })
                            }
                          >
                            <CheckCircle2 className="mr-1 h-3.5 w-3.5" />
                            Approve Draft SO &amp; Checklist
                          </Button>
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() =>
                              reviewSoMutation.mutate({
                                projectId: activeProject.id,
                                approve: false,
                              })
                            }
                          >
                            <XCircle className="mr-1 h-3.5 w-3.5" />
                            Reject SO
                          </Button>
                        </>
                      ) : null}
                      {activeProject.activities.length > 0 ? (
                        <>
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => remindTasksMutation.mutate(activeProject.id)}
                          >
                            <Bell className="mr-1 h-3.5 w-3.5" />
                            Remind Tasks
                          </Button>
                          <Button
                            size="sm"
                            onClick={() => submitMeasurementMutation.mutate(activeProject.id)}
                          >
                            <ClipboardCheck className="mr-1 h-3.5 w-3.5" />
                            Generate Measurement Sheet
                          </Button>
                        </>
                      ) : null}
                    </div>
                  </div>
                </CardHeader>
                <CardContent className="space-y-5">
                  <div>
                    <h3 className="mb-2 text-sm font-medium">
                      Activity Checklist &amp; Employee Assignments
                    </h3>
                    <div className="space-y-2">
                      {activeProject.activities.map((a) => (
                        <div
                          key={a.id}
                          className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-200 p-2.5 text-xs"
                        >
                          <div>
                            <span className="font-semibold text-slate-900">
                              #{a.sequence_order} {a.title}
                            </span>
                            <p className="text-slate-500">
                              Qty: {a.completed_quantity}/{a.planned_quantity} {a.unit} • Rate:{" "}
                              {a.unit_price} • Photos: {a.photos.length} • Status: {a.status}
                            </p>
                          </div>
                          <select
                            aria-label={`Assign ${a.title}`}
                            value={a.assigned_employee_id ?? ""}
                            onChange={(e) => {
                              if (e.target.value) {
                                assignMutation.mutate({
                                  activityId: a.id,
                                  employeeId: e.target.value,
                                });
                              }
                            }}
                            className="h-8 rounded border border-slate-200 bg-white px-2 text-xs"
                          >
                            <option value="">-- Assign Employee --</option>
                            {members.map((m) => (
                              <option key={m.user_id} value={m.user_id}>
                                {m.full_name} ({m.role})
                              </option>
                            ))}
                          </select>
                        </div>
                      ))}
                    </div>
                  </div>

                  {activeProject.measurement_sheets.length > 0 ? (
                    <div>
                      <h3 className="mb-2 text-sm font-medium">
                        Measurement Sheets &amp; Approval
                      </h3>
                      <div className="space-y-2">
                        {activeProject.measurement_sheets.map((ms) => (
                          <div
                            key={ms.id}
                            className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-200 p-2.5 text-xs"
                          >
                            <div>
                              <span className="font-semibold">Revision #{ms.revision_number}</span>{" "}
                              <Badge variant="outline">{ms.status}</Badge>
                              <p className="mt-1 text-slate-600">
                                Taxable: {ms.taxable_amount} • GST: {ms.gst_amount} • Total:{" "}
                                <strong>{ms.total_amount}</strong>
                              </p>
                            </div>
                            <div className="flex gap-2">
                              {ms.status === "pending_approval" ? (
                                <>
                                  <Button
                                    size="sm"
                                    onClick={() =>
                                      decideMeasurementMutation.mutate({
                                        measurementId: ms.id,
                                        approve: true,
                                      })
                                    }
                                  >
                                    Approve
                                  </Button>
                                  <Button
                                    size="sm"
                                    variant="outline"
                                    onClick={() =>
                                      decideMeasurementMutation.mutate({
                                        measurementId: ms.id,
                                        approve: false,
                                      })
                                    }
                                  >
                                    Reject
                                  </Button>
                                </>
                              ) : null}
                              {ms.status === "approved" ? (
                                <Button
                                  size="sm"
                                  onClick={() => generateInvoiceMutation.mutate(ms.id)}
                                >
                                  <FilePlus2 className="mr-1 h-3.5 w-3.5" />
                                  Generate Draft Invoice
                                </Button>
                              ) : null}
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  ) : null}

                  {activeProject.billings.length > 0 ? (
                    <div>
                      <div className="mb-2 flex items-center justify-between">
                        <h3 className="flex items-center gap-1.5 text-sm font-medium">
                          <ReceiptText className="h-4 w-4" />
                          Sales Invoices &amp; Receivables
                        </h3>
                        <Input
                          value={reminderEmail}
                          onChange={(e) => setReminderEmail(e.target.value)}
                          className="h-7 w-48 text-xs"
                          placeholder="Customer billing email"
                        />
                      </div>
                      <div className="space-y-2">
                        {activeProject.billings.map((b) => (
                          <div
                            key={b.id}
                            className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-200 p-2.5 text-xs"
                          >
                            <div>
                              <span className="font-semibold">{b.invoice_number}</span>{" "}
                              <Badge variant="outline">{b.status}</Badge>
                              <p className="mt-1 text-slate-600">
                                Total: <strong>{b.total_amount}</strong> • Due: {b.due_date}
                                {b.receivable_aging
                                  ? ` • AR Outstanding: ${b.receivable_aging.outstanding_amount} (${b.receivable_aging.aging_bucket})`
                                  : ""}
                              </p>
                            </div>
                            <div className="flex flex-wrap gap-2">
                              {b.status === "pending_reviewer" ? (
                                <Button
                                  size="sm"
                                  onClick={() =>
                                    billingActionMutation.mutate({
                                      billingId: b.id,
                                      action: "reviewer-approve",
                                    })
                                  }
                                >
                                  Reviewer Approve
                                </Button>
                              ) : null}
                              {b.status === "pending_checker" ? (
                                <Button
                                  size="sm"
                                  onClick={() =>
                                    billingActionMutation.mutate({
                                      billingId: b.id,
                                      action: "checker-approve",
                                    })
                                  }
                                >
                                  Checker Approve
                                </Button>
                              ) : null}
                              {(b.status === "approved" || b.status === "posted") && (
                                <Button
                                  size="sm"
                                  variant="outline"
                                  onClick={() =>
                                    billingActionMutation.mutate({
                                      billingId: b.id,
                                      action: "schedule-reminder",
                                    })
                                  }
                                >
                                  Schedule Payment Reminder
                                </Button>
                              )}
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  ) : null}
                </CardContent>
              </Card>
            ) : null}
          </div>
        </div>
      )}
    </div>
  );
}
