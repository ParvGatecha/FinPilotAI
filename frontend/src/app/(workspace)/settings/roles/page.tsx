"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiError, apiFetch, type RolePermissionMatrixItem } from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";

export default function RoleManagementPage() {
  const queryClient = useQueryClient();
  const { accessToken, activeOrganizationId, activeOrganization } = useAuth();

  const matrixQuery = useQuery({
    queryKey: ["role-permissions", activeOrganizationId],
    queryFn: () =>
      apiFetch<RolePermissionMatrixItem[]>("/api/v1/users/roles/permissions", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const updateMutation = useMutation({
    mutationFn: ({ role, grantedPermissions }: { role: string; grantedPermissions: string[] }) =>
      apiFetch<RolePermissionMatrixItem>(`/api/v1/users/roles/${role}/permissions`, {
        method: "PUT",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: { granted_permissions: grantedPermissions },
      }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({
        queryKey: ["role-permissions", activeOrganizationId],
      });
    },
  });

  const handleToggle = (item: RolePermissionMatrixItem, permission: string, checked: boolean) => {
    const current = new Set(
      item.permissions.filter((entry) => entry.granted).map((entry) => entry.permission),
    );
    if (checked) {
      current.add(permission);
    } else {
      current.delete(permission);
    }
    updateMutation.mutate({ role: item.role, grantedPermissions: Array.from(current) });
  };

  if (!accessToken || !activeOrganizationId) {
    return (
      <Card className="max-w-lg">
        <CardHeader>
          <CardTitle>Organization context required</CardTitle>
          <CardDescription>
            Sign in and select an organization to manage role permissions.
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

  const updateError =
    updateMutation.error instanceof ApiError
      ? updateMutation.error.message
      : updateMutation.error?.message;

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">Role Management</h1>
          <p className="mt-1 text-sm text-slate-600">
            Configure organization-scoped granular RBAC permissions for{" "}
            <span className="font-medium text-slate-900">
              {activeOrganization?.organization_name}
            </span>
            .
          </p>
        </div>
        <Link href="/settings/team">
          <Button variant="outline">Back to Team</Button>
        </Link>
      </div>

      {updateError && (
        <p className="rounded-md border border-red-200 bg-red-50 p-3 text-xs text-red-700">
          {updateError}
        </p>
      )}

      <div className="grid gap-4 lg:grid-cols-2">
        {matrixQuery.data?.map((roleItem) => (
          <Card key={roleItem.role}>
            <CardHeader>
              <CardTitle>{roleItem.role_label}</CardTitle>
              <CardDescription>Role key: {roleItem.role}</CardDescription>
            </CardHeader>
            <CardContent>
              <div className="space-y-2">
                {roleItem.permissions.map((perm) => (
                  <label
                    key={perm.permission}
                    className="flex items-center justify-between rounded-md border border-slate-100 px-3 py-2 text-sm hover:bg-slate-50"
                  >
                    <div>
                      <p className="font-medium text-slate-800">{perm.description}</p>
                      <p className="text-xs text-slate-500">{perm.permission}</p>
                    </div>
                    <input
                      type="checkbox"
                      checked={perm.granted}
                      disabled={updateMutation.isPending}
                      onChange={(e) => handleToggle(roleItem, perm.permission, e.target.checked)}
                      className="h-4 w-4 rounded border-slate-300"
                    />
                  </label>
                ))}
              </div>
            </CardContent>
          </Card>
        ))}
      </div>
    </div>
  );
}
