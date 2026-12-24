"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertCircle, CheckCircle2, Clock, RefreshCw, RotateCcw, XCircle } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  ApiError,
  apiFetch,
  type ApprovalHistoryEventRecord,
  type WorkflowInstanceRecord,
} from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";
import { cn } from "@/lib/utils";

type ApprovalTab = "pending" | "my-submissions" | "history" | "rejected" | "execution-failures";

const TABS: { id: ApprovalTab; label: string }[] = [
  { id: "pending", label: "Pending Approvals" },
  { id: "my-submissions", label: "My Submissions" },
  { id: "history", label: "Approval History" },
  { id: "rejected", label: "Rejected Transactions" },
  { id: "execution-failures", label: "Execution Failures" },
];

export function ApprovalsWorkspace() {
  const queryClient = useQueryClient();
  const { accessToken, activeOrganizationId } = useAuth();
  const [activeTab, setActiveTab] = useState<ApprovalTab>("pending");
  const [commentById, setCommentById] = useState<Record<string, string>>({});
  const [reasonById, setReasonById] = useState<Record<string, string>>({});

  const pendingQuery = useQuery({
    queryKey: ["approvals-pending", activeOrganizationId],
    queryFn: () =>
      apiFetch<WorkflowInstanceRecord[]>("/api/v1/approvals/pending", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const submissionsQuery = useQuery({
    queryKey: ["approvals-my-submissions", activeOrganizationId],
    queryFn: () =>
      apiFetch<WorkflowInstanceRecord[]>("/api/v1/approvals/my-submissions", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const rejectedQuery = useQuery({
    queryKey: ["approvals-rejected", activeOrganizationId],
    queryFn: () =>
      apiFetch<WorkflowInstanceRecord[]>("/api/v1/approvals/rejected", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const failuresQuery = useQuery({
    queryKey: ["approvals-failures", activeOrganizationId],
    queryFn: () =>
      apiFetch<WorkflowInstanceRecord[]>("/api/v1/approvals/execution-failures", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const historyQuery = useQuery({
    queryKey: ["approvals-history", activeOrganizationId],
    queryFn: () =>
      apiFetch<ApprovalHistoryEventRecord[]>("/api/v1/approvals/history", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const refreshAll = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["approvals-pending", activeOrganizationId] }),
      queryClient.invalidateQueries({
        queryKey: ["approvals-my-submissions", activeOrganizationId],
      }),
      queryClient.invalidateQueries({ queryKey: ["approvals-rejected", activeOrganizationId] }),
      queryClient.invalidateQueries({ queryKey: ["approvals-failures", activeOrganizationId] }),
      queryClient.invalidateQueries({ queryKey: ["approvals-history", activeOrganizationId] }),
    ]);
  };

  const approveMutation = useMutation({
    mutationFn: (instanceId: string) =>
      apiFetch<WorkflowInstanceRecord>(`/api/v1/approvals/${instanceId}/approve`, {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: { comment: commentById[instanceId] || undefined },
      }),
    onSuccess: refreshAll,
  });

  const rejectMutation = useMutation({
    mutationFn: ({ instanceId, correction }: { instanceId: string; correction: boolean }) =>
      apiFetch<WorkflowInstanceRecord>(
        `/api/v1/approvals/${instanceId}/${correction ? "request-correction" : "reject"}`,
        {
          method: "POST",
          token: accessToken,
          organizationId: activeOrganizationId,
          body: {
            reason: reasonById[instanceId] || "Policy or documentation check failed.",
            comment: commentById[instanceId] || undefined,
          },
        },
      ),
    onSuccess: refreshAll,
  });

  const resubmitMutation = useMutation({
    mutationFn: (instanceId: string) =>
      apiFetch<WorkflowInstanceRecord>(`/api/v1/approvals/${instanceId}/resubmit`, {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: { comment: commentById[instanceId] || "Resubmitted after review" },
      }),
    onSuccess: refreshAll,
  });

  const executeOrRetryMutation = useMutation({
    mutationFn: ({ instanceId, isRetry }: { instanceId: string; isRetry: boolean }) =>
      apiFetch<WorkflowInstanceRecord>(
        `/api/v1/workflows/instances/${instanceId}/${isRetry ? "retry" : "execute"}`,
        {
          method: "POST",
          token: accessToken,
          organizationId: activeOrganizationId,
          body: isRetry ? undefined : { force_run: true },
        },
      ),
    onSuccess: refreshAll,
  });

  if (!accessToken || !activeOrganizationId) {
    return (
      <Card className="max-w-lg">
        <CardHeader>
          <CardTitle>Organization context required</CardTitle>
          <CardDescription>
            Sign in and select an organization to review approvals and workflow executions.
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

  const activeError =
    (approveMutation.error instanceof ApiError && approveMutation.error.message) ||
    (rejectMutation.error instanceof ApiError && rejectMutation.error.message) ||
    (resubmitMutation.error instanceof ApiError && resubmitMutation.error.message) ||
    (executeOrRetryMutation.error instanceof ApiError && executeOrRetryMutation.error.message) ||
    null;

  const currentItems =
    activeTab === "pending"
      ? (pendingQuery.data ?? [])
      : activeTab === "my-submissions"
        ? (submissionsQuery.data ?? [])
        : activeTab === "rejected"
          ? (rejectedQuery.data ?? [])
          : activeTab === "execution-failures"
            ? (failuresQuery.data ?? [])
            : [];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
            Approvals &amp; Workflow Execution Console
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Multi-stage maker-checker sign-off, immutable approval history, and sequential task
            recovery.
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={refreshAll}>
          <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
          Refresh
        </Button>
      </div>

      {/* Summary Tabs */}
      <div className="flex flex-wrap gap-2 border-b border-slate-200 pb-3">
        {TABS.map((tab) => {
          const count =
            tab.id === "pending"
              ? pendingQuery.data?.length
              : tab.id === "my-submissions"
                ? submissionsQuery.data?.length
                : tab.id === "rejected"
                  ? rejectedQuery.data?.length
                  : tab.id === "execution-failures"
                    ? failuresQuery.data?.length
                    : historyQuery.data?.length;
          return (
            <button
              key={tab.id}
              type="button"
              onClick={() => setActiveTab(tab.id)}
              className={cn(
                "rounded-lg px-3 py-1.5 text-sm font-medium transition-colors",
                activeTab === tab.id
                  ? "bg-slate-900 text-white"
                  : "bg-white text-slate-600 hover:bg-slate-100",
              )}
            >
              {tab.label} {count !== undefined ? `(${count})` : ""}
            </button>
          );
        })}
      </div>

      {activeError && (
        <div className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">
          {activeError}
        </div>
      )}

      {activeTab === "history" ? (
        <Card>
          <CardHeader>
            <CardTitle>Immutable Approval History</CardTitle>
            <CardDescription>
              Append-only audit trail enforced by database triggers and ORM guards.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            {historyQuery.data && historyQuery.data.length > 0 ? (
              historyQuery.data.map((ev) => (
                <div
                  key={ev.id}
                  className="flex flex-wrap items-start justify-between gap-2 rounded-lg border border-slate-200 p-3 text-xs"
                >
                  <div>
                    <p className="font-semibold text-slate-900">
                      {ev.action} · {ev.from_status ?? "init"} → {ev.to_status}
                    </p>
                    <p className="mt-0.5 text-slate-600">
                      Stage: {ev.stage_name} · Role: {ev.actor_role ?? "system"}
                    </p>
                    {ev.comment && <p className="mt-1 text-slate-700">Comment: {ev.comment}</p>}
                    {ev.reason && <p className="mt-1 text-red-700">Reason: {ev.reason}</p>}
                  </div>
                  <span className="text-slate-400">{new Date(ev.created_at).toLocaleString()}</span>
                </div>
              ))
            ) : (
              <p className="text-sm text-slate-500">No approval history events recorded yet.</p>
            )}
          </CardContent>
        </Card>
      ) : (
        <div className="space-y-4">
          {currentItems.length === 0 ? (
            <Card>
              <CardContent className="flex h-36 items-center justify-center text-sm text-slate-500">
                No transactions in this queue.
              </CardContent>
            </Card>
          ) : (
            currentItems.map((item) => (
              <Card key={item.id}>
                <CardHeader>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <CardTitle>{item.title}</CardTitle>
                      <CardDescription>
                        {item.resource_type} · {item.amount} {item.currency} · Submission #
                        {item.submission_count}
                      </CardDescription>
                    </div>
                    <Badge
                      variant={
                        item.status === "completed" || item.status === "approved"
                          ? "success"
                          : item.status === "rejected" ||
                              item.status === "failed" ||
                              item.status === "requires_correction"
                            ? "warning"
                            : "outline"
                      }
                    >
                      {item.status.toUpperCase()}
                    </Badge>
                  </div>
                </CardHeader>
                <CardContent className="space-y-4">
                  {/* Stage Progress */}
                  <div className="flex flex-wrap items-center gap-2 text-xs">
                    <span className="text-slate-500">Required stages:</span>
                    {item.required_stages.map((st) => {
                      const done = item.completed_stages.includes(st);
                      return (
                        <Badge key={st} variant={done ? "success" : "outline"}>
                          {done ? "✓ " : ""}
                          {st}
                        </Badge>
                      );
                    })}
                  </div>

                  {item.rejection_reason && (
                    <div className="rounded-md border border-amber-200 bg-amber-50 p-2.5 text-xs text-amber-900">
                      <strong>Rejection / Correction Reason:</strong> {item.rejection_reason}
                    </div>
                  )}

                  {/* Sequential Execution Tasks */}
                  {item.tasks.length > 0 && (
                    <div className="space-y-1.5 rounded-md border border-slate-200 bg-slate-50 p-3 text-xs">
                      <p className="font-semibold text-slate-700">Sequential Execution Tasks</p>
                      {item.tasks.map((t) => (
                        <div key={t.id} className="flex items-center justify-between gap-2">
                          <span>
                            {t.sequence_order}. {t.task_name} ({t.task_type})
                          </span>
                          <div className="flex items-center gap-2">
                            {t.error_message && (
                              <span className="text-red-600">{t.error_message}</span>
                            )}
                            <Badge variant={t.status === "succeeded" ? "success" : "outline"}>
                              {t.status} (attempts: {t.attempts})
                            </Badge>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}

                  {/* Action Controls */}
                  {(item.status === "reviewer_approval" || item.status === "checker_approval") && (
                    <div className="grid gap-2 sm:grid-cols-3">
                      <Input
                        placeholder="Approval comment (optional)"
                        value={commentById[item.id] ?? ""}
                        onChange={(e) =>
                          setCommentById((prev) => ({ ...prev, [item.id]: e.target.value }))
                        }
                      />
                      <Input
                        placeholder="Rejection / correction reason"
                        value={reasonById[item.id] ?? ""}
                        onChange={(e) =>
                          setReasonById((prev) => ({ ...prev, [item.id]: e.target.value }))
                        }
                      />
                      <div className="flex flex-wrap gap-2">
                        <Button
                          size="sm"
                          onClick={() => approveMutation.mutate(item.id)}
                          disabled={approveMutation.isPending}
                        >
                          <CheckCircle2 className="mr-1 h-3.5 w-3.5" />
                          Approve
                        </Button>
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() =>
                            rejectMutation.mutate({ instanceId: item.id, correction: true })
                          }
                        >
                          <Clock className="mr-1 h-3.5 w-3.5" />
                          Correction
                        </Button>
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() =>
                            rejectMutation.mutate({ instanceId: item.id, correction: false })
                          }
                        >
                          <XCircle className="mr-1 h-3.5 w-3.5 text-red-600" />
                          Reject
                        </Button>
                      </div>
                    </div>
                  )}

                  {(item.status === "rejected" || item.status === "requires_correction") && (
                    <div className="flex items-center gap-2">
                      <Button
                        size="sm"
                        onClick={() => resubmitMutation.mutate(item.id)}
                        disabled={resubmitMutation.isPending}
                      >
                        <RotateCcw className="mr-1.5 h-3.5 w-3.5" />
                        Resubmit for Approval
                      </Button>
                    </div>
                  )}

                  {item.status === "failed" && (
                    <div className="flex items-center gap-2">
                      <Button
                        size="sm"
                        onClick={() =>
                          executeOrRetryMutation.mutate({ instanceId: item.id, isRetry: true })
                        }
                        disabled={executeOrRetryMutation.isPending}
                      >
                        <AlertCircle className="mr-1.5 h-3.5 w-3.5" />
                        Retry Failed Execution
                      </Button>
                    </div>
                  )}
                </CardContent>
              </Card>
            ))
          )}
        </div>
      )}
    </div>
  );
}
