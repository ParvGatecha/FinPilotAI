"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError, apiFetch, type InvitationRecord, type MemberRecord } from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";

const ALL_ROLES = [
  { value: "super_admin", label: "Super Admin" },
  { value: "organization_owner", label: "Organization Owner" },
  { value: "administrator", label: "Administrator" },
  { value: "accountant", label: "Accountant" },
  { value: "reviewer", label: "Reviewer" },
  { value: "checker", label: "Checker" },
  { value: "employee", label: "Employee" },
  { value: "read_only", label: "Read Only" },
] as const;

const inviteSchema = z.object({
  email: z.string().email("Enter a valid email address."),
  role: z.string().min(1),
});

type InviteValues = z.infer<typeof inviteSchema>;

export default function TeamManagementPage() {
  const queryClient = useQueryClient();
  const { accessToken, activeOrganizationId, activeOrganization } = useAuth();

  const membersQuery = useQuery({
    queryKey: ["org-members", activeOrganizationId],
    queryFn: () =>
      apiFetch<MemberRecord[]>("/api/v1/users/members", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const invitationsQuery = useQuery({
    queryKey: ["org-invitations", activeOrganizationId],
    queryFn: () =>
      apiFetch<InvitationRecord[]>("/api/v1/users/invitations", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const {
    register,
    handleSubmit,
    reset,
    formState: { errors },
  } = useForm<InviteValues>({
    resolver: zodResolver(inviteSchema),
    defaultValues: { role: "accountant" },
  });

  const inviteMutation = useMutation({
    mutationFn: (values: InviteValues) =>
      apiFetch<InvitationRecord>("/api/v1/users/invitations", {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: values,
      }),
    onSuccess: async () => {
      reset({ email: "", role: "accountant" });
      await queryClient.invalidateQueries({ queryKey: ["org-invitations", activeOrganizationId] });
    },
  });

  const roleMutation = useMutation({
    mutationFn: ({ memberId, role }: { memberId: string; role: string }) =>
      apiFetch<MemberRecord>(`/api/v1/users/members/${memberId}/role`, {
        method: "PATCH",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: { role },
      }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["org-members", activeOrganizationId] });
    },
  });

  const removeMemberMutation = useMutation({
    mutationFn: (memberId: string) =>
      apiFetch<void>(`/api/v1/users/members/${memberId}`, {
        method: "DELETE",
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["org-members", activeOrganizationId] });
    },
  });

  const revokeInviteMutation = useMutation({
    mutationFn: (invitationId: string) =>
      apiFetch<void>(`/api/v1/users/invitations/${invitationId}`, {
        method: "DELETE",
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["org-invitations", activeOrganizationId] });
    },
  });

  if (!accessToken || !activeOrganizationId) {
    return (
      <Card className="max-w-lg">
        <CardHeader>
          <CardTitle>Organization context required</CardTitle>
          <CardDescription>
            Sign in and select an organization to manage team members.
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

  const inviteError =
    inviteMutation.error instanceof ApiError
      ? inviteMutation.error.message
      : inviteMutation.error?.message;

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">Team Management</h1>
          <p className="mt-1 text-sm text-slate-600">
            Invite team members and manage organization roles for{" "}
            <span className="font-medium text-slate-900">
              {activeOrganization?.organization_name}
            </span>
            .
          </p>
        </div>
        <Link href="/settings/roles">
          <Button variant="outline">Configure Role Permissions</Button>
        </Link>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Invite Team Member</CardTitle>
          <CardDescription>
            Invited users receive a single-use token bound to their email address.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <form
            onSubmit={handleSubmit((values) => inviteMutation.mutate(values))}
            className="grid gap-4 sm:grid-cols-3"
          >
            <div className="space-y-1.5">
              <Label htmlFor="invite-email">Email</Label>
              <Input
                id="invite-email"
                type="email"
                placeholder="accountant@company.com"
                {...register("email")}
              />
              {errors.email && <p className="text-xs text-red-600">{errors.email.message}</p>}
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="invite-role">Role</Label>
              <select
                id="invite-role"
                {...register("role")}
                className="h-9 w-full rounded-md border border-slate-200 bg-white px-3 text-sm"
              >
                {ALL_ROLES.map((r) => (
                  <option key={r.value} value={r.value}>
                    {r.label}
                  </option>
                ))}
              </select>
            </div>

            <div className="flex items-end">
              <Button type="submit" className="w-full" disabled={inviteMutation.isPending}>
                {inviteMutation.isPending ? "Sending..." : "Send Invitation"}
              </Button>
            </div>
          </form>

          {inviteError && <p className="mt-3 text-xs text-red-600">{inviteError}</p>}
          {inviteMutation.data?.invite_token && (
            <div className="mt-3 rounded-md border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-800">
              Invitation created for <strong>{inviteMutation.data.email}</strong>. Share token:{" "}
              <code className="rounded bg-white px-1.5 py-0.5 font-mono">
                {inviteMutation.data.invite_token}
              </code>
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Active Members</CardTitle>
          <CardDescription>Users currently authorized in this organization.</CardDescription>
        </CardHeader>
        <CardContent>
          <div className="space-y-3">
            {membersQuery.data?.map((member) => (
              <div
                key={member.member_id}
                className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-200 p-3 text-sm"
              >
                <div>
                  <p className="font-medium text-slate-900">
                    {member.full_name}
                    {member.job_title ? (
                      <span className="ml-2 text-xs font-normal text-slate-500">
                        &bull; {member.job_title}
                      </span>
                    ) : null}
                  </p>
                  <p className="text-xs text-slate-500">{member.email}</p>
                </div>
                <div className="flex items-center gap-2">
                  <select
                    aria-label={`Role for ${member.email}`}
                    value={member.role}
                    onChange={(e) =>
                      roleMutation.mutate({ memberId: member.member_id, role: e.target.value })
                    }
                    className="h-8 rounded-md border border-slate-200 bg-white px-2 text-xs"
                  >
                    {ALL_ROLES.map((r) => (
                      <option key={r.value} value={r.value}>
                        {r.label}
                      </option>
                    ))}
                  </select>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => removeMemberMutation.mutate(member.member_id)}
                  >
                    Remove
                  </Button>
                </div>
              </div>
            ))}
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Invitations</CardTitle>
          <CardDescription>Pending and historical organization invitations.</CardDescription>
        </CardHeader>
        <CardContent>
          {invitationsQuery.isError ? (
            <p className="text-sm text-slate-500">
              Only administrators or owners with `users:manage` permission can view invitations.
            </p>
          ) : (
            <div className="space-y-2">
              {invitationsQuery.data?.map((inv) => (
                <div
                  key={inv.id}
                  className="flex items-center justify-between rounded-lg border border-slate-200 p-3 text-sm"
                >
                  <div>
                    <p className="font-medium">{inv.email}</p>
                    <p className="text-xs text-slate-500">Role: {inv.role}</p>
                  </div>
                  <div className="flex items-center gap-2">
                    <Badge variant={inv.status === "pending" ? "warning" : "outline"}>
                      {inv.status}
                    </Badge>
                    {inv.status === "pending" && (
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => revokeInviteMutation.mutate(inv.id)}
                      >
                        Revoke
                      </Button>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
