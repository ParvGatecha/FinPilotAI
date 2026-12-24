"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError, apiFetch, type OrganizationRecord } from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";

const orgSchema = z.object({
  name: z.string().min(2, "Organization name is required."),
  legal_name: z.string().optional(),
  base_currency: z.string().length(3, "Use a 3-letter currency code (e.g. INR, USD)."),
  country: z.string().length(2, "Use a 2-letter country code (e.g. IN, US)."),
  timezone: z.string().min(2),
  fiscal_year_start_month: z.coerce.number().int().min(1).max(12),
});

type OrgValues = z.infer<typeof orgSchema>;

export default function OrganizationOnboardingPage() {
  const router = useRouter();
  const { accessToken, refreshMe, setActiveOrganizationId } = useAuth();
  const {
    register,
    handleSubmit,
    formState: { errors },
  } = useForm<OrgValues>({
    resolver: zodResolver(orgSchema),
    defaultValues: {
      base_currency: "INR",
      country: "IN",
      timezone: "Asia/Kolkata",
      fiscal_year_start_month: 4,
    },
  });

  const createOrgMutation = useMutation({
    mutationFn: (values: OrgValues) =>
      apiFetch<OrganizationRecord>("/api/v1/organizations", {
        method: "POST",
        token: accessToken,
        body: values,
      }),
    onSuccess: async (org) => {
      await refreshMe();
      setActiveOrganizationId(org.id);
      router.push("/onboarding/company");
    },
  });

  const errorMessage =
    createOrgMutation.error instanceof ApiError
      ? createOrgMutation.error.message
      : createOrgMutation.error?.message;

  if (!accessToken) {
    return (
      <Card className="max-w-lg">
        <CardHeader>
          <CardTitle>Sign in required</CardTitle>
          <CardDescription>Please sign in before creating an organization.</CardDescription>
        </CardHeader>
        <CardContent>
          <Link href="/login">
            <Button>Go to Sign In</Button>
          </Link>
        </CardContent>
      </Card>
    );
  }

  return (
    <div className="mx-auto max-w-2xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
          Organization Onboarding
        </h1>
        <p className="mt-1 text-sm text-slate-600">
          Create a tenant workspace. You will be assigned as the Organization Owner with full
          governance controls.
        </p>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Organization Details</CardTitle>
          <CardDescription>
            Every company, invoice, approval, and audit log belongs to an organization.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <form
            onSubmit={handleSubmit((values) => createOrgMutation.mutate(values))}
            className="space-y-4"
          >
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-1.5 sm:col-span-2">
                <Label htmlFor="name">Organization Name</Label>
                <Input id="name" placeholder="Acme Industries Group" {...register("name")} />
                {errors.name && <p className="text-xs text-red-600">{errors.name.message}</p>}
              </div>

              <div className="space-y-1.5 sm:col-span-2">
                <Label htmlFor="legal_name">Legal Name (optional)</Label>
                <Input
                  id="legal_name"
                  placeholder="Acme Industries Holdings Pvt Ltd"
                  {...register("legal_name")}
                />
              </div>

              <div className="space-y-1.5">
                <Label htmlFor="base_currency">Base Currency</Label>
                <Input id="base_currency" maxLength={3} {...register("base_currency")} />
                {errors.base_currency && (
                  <p className="text-xs text-red-600">{errors.base_currency.message}</p>
                )}
              </div>

              <div className="space-y-1.5">
                <Label htmlFor="country">Country Code</Label>
                <Input id="country" maxLength={2} {...register("country")} />
                {errors.country && <p className="text-xs text-red-600">{errors.country.message}</p>}
              </div>

              <div className="space-y-1.5">
                <Label htmlFor="timezone">Timezone</Label>
                <Input id="timezone" {...register("timezone")} />
              </div>

              <div className="space-y-1.5">
                <Label htmlFor="fiscal_year_start_month">Fiscal Year Start Month (1-12)</Label>
                <Input
                  id="fiscal_year_start_month"
                  type="number"
                  min={1}
                  max={12}
                  {...register("fiscal_year_start_month")}
                />
              </div>
            </div>

            {errorMessage && (
              <p className="rounded-md border border-red-200 bg-red-50 p-3 text-xs text-red-700">
                {errorMessage}
              </p>
            )}

            <div className="flex items-center justify-between pt-2">
              <Link
                href="/invitations/accept"
                className="text-xs font-medium text-slate-600 underline hover:text-slate-900"
              >
                Have an invitation token instead?
              </Link>
              <Button type="submit" disabled={createOrgMutation.isPending}>
                {createOrgMutation.isPending
                  ? "Creating organization..."
                  : "Create Organization & Continue"}
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>
    </div>
  );
}
