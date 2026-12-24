"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useEffect } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError, apiFetch, type CompanyRecord, type UserProfileRecord } from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";

const profileSchema = z.object({
  full_name: z.string().min(2),
  phone: z.string().optional(),
  job_title: z.string().optional(),
});

type ProfileValues = z.infer<typeof profileSchema>;

export default function SettingsPage() {
  const { accessToken, activeOrganizationId, activeOrganization, refreshMe } = useAuth();

  const profileQuery = useQuery({
    queryKey: ["my-profile", accessToken],
    queryFn: () => apiFetch<UserProfileRecord>("/api/v1/users/me", { token: accessToken }),
    enabled: Boolean(accessToken),
  });

  const companiesQuery = useQuery({
    queryKey: ["companies", activeOrganizationId],
    queryFn: () =>
      apiFetch<CompanyRecord[]>("/api/v1/organizations/current/companies", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const { register, handleSubmit, reset } = useForm<ProfileValues>({
    resolver: zodResolver(profileSchema),
  });

  useEffect(() => {
    if (profileQuery.data) {
      reset({
        full_name: profileQuery.data.full_name,
        phone: profileQuery.data.phone ?? "",
        job_title: profileQuery.data.job_title ?? "",
      });
    }
  }, [profileQuery.data, reset]);

  const updateProfileMutation = useMutation({
    mutationFn: (values: ProfileValues) =>
      apiFetch<UserProfileRecord>("/api/v1/users/me", {
        method: "PATCH",
        token: accessToken,
        body: values,
      }),
    onSuccess: async () => {
      await refreshMe();
    },
  });

  const profileError =
    updateProfileMutation.error instanceof ApiError
      ? updateProfileMutation.error.message
      : updateProfileMutation.error?.message;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
            Organization &amp; Profile Settings
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Manage your user profile, multi-company entities, team members, and RBAC permissions.
          </p>
        </div>
        <div className="flex gap-2">
          <Link href="/settings/team">
            <Button variant="outline">Team Management</Button>
          </Link>
          <Link href="/settings/roles">
            <Button variant="outline">Role Management</Button>
          </Link>
          <Link href="/onboarding/company">
            <Button>New Company Wizard</Button>
          </Link>
        </div>
      </div>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>User Profile</CardTitle>
            <CardDescription>
              Synced with Supabase Auth ({profileQuery.data?.email ?? "not signed in"})
            </CardDescription>
          </CardHeader>
          <CardContent>
            {!accessToken ? (
              <Link href="/login">
                <Button>Sign in to manage profile</Button>
              </Link>
            ) : (
              <form
                onSubmit={handleSubmit((values) => updateProfileMutation.mutate(values))}
                className="space-y-4"
              >
                <div className="space-y-1.5">
                  <Label htmlFor="full_name">Full Name</Label>
                  <Input id="full_name" {...register("full_name")} />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="job_title">Job Title</Label>
                  <Input
                    id="job_title"
                    placeholder="Finance Controller"
                    {...register("job_title")}
                  />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="phone">Phone</Label>
                  <Input id="phone" placeholder="+91-98..." {...register("phone")} />
                </div>
                {profileError && <p className="text-xs text-red-600">{profileError}</p>}
                {updateProfileMutation.isSuccess && (
                  <p className="text-xs text-emerald-700">Profile updated.</p>
                )}
                <Button type="submit" disabled={updateProfileMutation.isPending}>
                  {updateProfileMutation.isPending ? "Saving..." : "Save Profile"}
                </Button>
              </form>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <div className="flex items-center justify-between">
              <div>
                <CardTitle>Companies in Organization</CardTitle>
                <CardDescription>
                  {activeOrganization
                    ? `${activeOrganization.organization_name} (${activeOrganization.role})`
                    : "Select or create an organization"}
                </CardDescription>
              </div>
              <Link href="/onboarding/organization">
                <Button variant="outline" size="sm">
                  New Org
                </Button>
              </Link>
            </div>
          </CardHeader>
          <CardContent>
            {companiesQuery.data && companiesQuery.data.length > 0 ? (
              <ul className="space-y-3">
                {companiesQuery.data.map((company) => (
                  <li
                    key={company.id}
                    className="flex items-center justify-between rounded-lg border border-slate-200 p-3 text-sm"
                  >
                    <div>
                      <p className="font-medium text-slate-900">
                        {company.name}{" "}
                        <span className="text-xs text-slate-500">({company.code})</span>
                      </p>
                      <p className="text-xs text-slate-500">
                        {company.legal_name} · {company.base_currency}
                        {company.tax_id ? ` · Tax ID: ${company.tax_id}` : ""}
                      </p>
                    </div>
                    {company.is_default && <Badge variant="success">Default</Badge>}
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-sm text-slate-500">
                No companies created yet for this organization.
              </p>
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
