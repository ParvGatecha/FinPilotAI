"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError, apiFetch, type CompanyRecord } from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";

const companyWizardSchema = z.object({
  name: z.string().min(2, "Company display name is required."),
  legal_name: z.string().min(2, "Legal entity name is required."),
  code: z.string().min(2, "Short entity code is required (e.g. ACME-IN).").max(32),
  tax_id: z.string().optional(),
  pan: z.string().optional(),
  base_currency: z.string().length(3),
  country: z.string().length(2),
  city: z.string().optional(),
  state: z.string().optional(),
  is_default: z.boolean(),
  fiscal_year_start_month: z.coerce.number().int().min(1).max(12),
  accounting_method: z.enum(["accrual", "cash"]),
  invoice_prefix: z.string().min(1).max(24),
  next_invoice_number: z.coerce.number().int().min(1),
  gst_enabled: z.boolean(),
  tds_enabled: z.boolean(),
  require_maker_checker: z.boolean(),
  default_payment_terms_days: z.coerce.number().int().min(0).max(365),
});

type CompanyWizardValues = z.infer<typeof companyWizardSchema>;

export default function CompanyWizardPage() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const { accessToken, activeOrganizationId, activeOrganization } = useAuth();
  const [step, setStep] = useState<1 | 2 | 3>(1);

  const {
    register,
    handleSubmit,
    trigger,
    getValues,
    formState: { errors },
  } = useForm<CompanyWizardValues>({
    resolver: zodResolver(companyWizardSchema),
    defaultValues: {
      base_currency: activeOrganization?.base_currency ?? "INR",
      country: "IN",
      is_default: true,
      fiscal_year_start_month: 4,
      accounting_method: "accrual",
      invoice_prefix: "INV",
      next_invoice_number: 1,
      gst_enabled: true,
      tds_enabled: true,
      require_maker_checker: true,
      default_payment_terms_days: 30,
    },
  });

  const createCompanyMutation = useMutation({
    mutationFn: (values: CompanyWizardValues) =>
      apiFetch<CompanyRecord>("/api/v1/organizations/current/companies", {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: {
          name: values.name,
          legal_name: values.legal_name,
          code: values.code,
          tax_id: values.tax_id || undefined,
          pan: values.pan || undefined,
          base_currency: values.base_currency,
          country: values.country,
          city: values.city || undefined,
          state: values.state || undefined,
          is_default: values.is_default,
          settings: {
            fiscal_year_start_month: values.fiscal_year_start_month,
            accounting_method: values.accounting_method,
            invoice_prefix: values.invoice_prefix,
            next_invoice_number: values.next_invoice_number,
            gst_enabled: values.gst_enabled,
            tds_enabled: values.tds_enabled,
            require_maker_checker: values.require_maker_checker,
            default_payment_terms_days: values.default_payment_terms_days,
          },
        },
      }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["companies", activeOrganizationId] });
      router.push("/settings");
    },
  });

  const handleNextFromStep1 = async () => {
    const valid = await trigger(["name", "legal_name", "code", "base_currency", "country"]);
    if (valid) setStep(2);
  };

  const handleNextFromStep2 = async () => {
    const valid = await trigger([
      "fiscal_year_start_month",
      "accounting_method",
      "invoice_prefix",
      "next_invoice_number",
      "default_payment_terms_days",
    ]);
    if (valid) setStep(3);
  };

  if (!accessToken || !activeOrganizationId) {
    return (
      <Card className="max-w-lg">
        <CardHeader>
          <CardTitle>Organization required</CardTitle>
          <CardDescription>
            Select or create an organization before adding a company entity.
          </CardDescription>
        </CardHeader>
        <CardContent className="flex gap-2">
          <Link href="/onboarding/organization">
            <Button>Create Organization</Button>
          </Link>
          <Link href="/login">
            <Button variant="outline">Sign In</Button>
          </Link>
        </CardContent>
      </Card>
    );
  }

  const values = getValues();
  const errorMessage =
    createCompanyMutation.error instanceof ApiError
      ? createCompanyMutation.error.message
      : createCompanyMutation.error?.message;

  return (
    <div className="mx-auto max-w-2xl space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
            Company Creation Wizard
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Configure a legal company inside{" "}
            <span className="font-medium text-slate-900">
              {activeOrganization?.organization_name}
            </span>
            .
          </p>
        </div>
        <Badge variant="outline">Step {step} of 3</Badge>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>
            {step === 1
              ? "Step 1: Legal Entity & Tax Identity"
              : step === 2
                ? "Step 2: Accounting & Compliance Controls"
                : "Step 3: Review & Confirm"}
          </CardTitle>
          <CardDescription>
            Organizations can operate multiple companies with isolated company settings.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <form
            onSubmit={handleSubmit((formValues) => createCompanyMutation.mutate(formValues))}
            className="space-y-4"
          >
            {step === 1 && (
              <div className="grid gap-4 sm:grid-cols-2">
                <div className="space-y-1.5 sm:col-span-2">
                  <Label htmlFor="name">Company Name</Label>
                  <Input id="name" placeholder="Acme India" {...register("name")} />
                  {errors.name && <p className="text-xs text-red-600">{errors.name.message}</p>}
                </div>

                <div className="space-y-1.5 sm:col-span-2">
                  <Label htmlFor="legal_name">Registered Legal Name</Label>
                  <Input
                    id="legal_name"
                    placeholder="Acme India Private Limited"
                    {...register("legal_name")}
                  />
                  {errors.legal_name && (
                    <p className="text-xs text-red-600">{errors.legal_name.message}</p>
                  )}
                </div>

                <div className="space-y-1.5">
                  <Label htmlFor="code">Company Code</Label>
                  <Input id="code" placeholder="ACME-IN" {...register("code")} />
                  {errors.code && <p className="text-xs text-red-600">{errors.code.message}</p>}
                </div>

                <div className="space-y-1.5">
                  <Label htmlFor="tax_id">GSTIN / Tax ID</Label>
                  <Input id="tax_id" placeholder="27AAACA1234A1Z5" {...register("tax_id")} />
                </div>

                <div className="space-y-1.5">
                  <Label htmlFor="pan">PAN</Label>
                  <Input id="pan" placeholder="AAACA1234A" {...register("pan")} />
                </div>

                <div className="space-y-1.5">
                  <Label htmlFor="base_currency">Currency</Label>
                  <Input id="base_currency" maxLength={3} {...register("base_currency")} />
                </div>

                <div className="space-y-1.5">
                  <Label htmlFor="country">Country</Label>
                  <Input id="country" maxLength={2} {...register("country")} />
                </div>

                <div className="space-y-1.5">
                  <Label htmlFor="state">State / Region</Label>
                  <Input id="state" placeholder="Maharashtra" {...register("state")} />
                </div>

                <label className="flex items-center gap-2 text-sm text-slate-700 sm:col-span-2">
                  <input type="checkbox" {...register("is_default")} />
                  Set as default company for this organization
                </label>

                <div className="flex justify-end sm:col-span-2">
                  <Button type="button" onClick={handleNextFromStep1}>
                    Continue to Accounting Controls
                  </Button>
                </div>
              </div>
            )}

            {step === 2 && (
              <div className="grid gap-4 sm:grid-cols-2">
                <div className="space-y-1.5">
                  <Label htmlFor="accounting_method">Accounting Method</Label>
                  <select
                    id="accounting_method"
                    {...register("accounting_method")}
                    className="h-9 w-full rounded-md border border-slate-200 bg-white px-3 text-sm"
                  >
                    <option value="accrual">Accrual</option>
                    <option value="cash">Cash</option>
                  </select>
                </div>

                <div className="space-y-1.5">
                  <Label htmlFor="fiscal_year_start_month">Fiscal Year Start Month</Label>
                  <Input
                    id="fiscal_year_start_month"
                    type="number"
                    min={1}
                    max={12}
                    {...register("fiscal_year_start_month")}
                  />
                </div>

                <div className="space-y-1.5">
                  <Label htmlFor="invoice_prefix">Invoice Prefix</Label>
                  <Input id="invoice_prefix" {...register("invoice_prefix")} />
                </div>

                <div className="space-y-1.5">
                  <Label htmlFor="next_invoice_number">Starting Invoice Number</Label>
                  <Input
                    id="next_invoice_number"
                    type="number"
                    min={1}
                    {...register("next_invoice_number")}
                  />
                </div>

                <div className="space-y-1.5">
                  <Label htmlFor="default_payment_terms_days">Payment Terms (Days)</Label>
                  <Input
                    id="default_payment_terms_days"
                    type="number"
                    min={0}
                    max={365}
                    {...register("default_payment_terms_days")}
                  />
                </div>

                <div className="space-y-2 sm:col-span-2">
                  <label className="flex items-center gap-2 text-sm text-slate-700">
                    <input type="checkbox" {...register("gst_enabled")} />
                    Enable GST compliance rules
                  </label>
                  <label className="flex items-center gap-2 text-sm text-slate-700">
                    <input type="checkbox" {...register("tds_enabled")} />
                    Enable TDS withholding rules
                  </label>
                  <label className="flex items-center gap-2 text-sm text-slate-700">
                    <input type="checkbox" {...register("require_maker_checker")} />
                    Enforce maker-checker approval before ledger posting
                  </label>
                </div>

                <div className="flex justify-between sm:col-span-2">
                  <Button type="button" variant="outline" onClick={() => setStep(1)}>
                    Back
                  </Button>
                  <Button type="button" onClick={handleNextFromStep2}>
                    Review Configuration
                  </Button>
                </div>
              </div>
            )}

            {step === 3 && (
              <div className="space-y-4">
                <div className="rounded-lg border border-slate-200 bg-slate-50 p-4 text-sm">
                  <dl className="grid gap-2 sm:grid-cols-2">
                    <div>
                      <dt className="text-xs text-slate-500">Company</dt>
                      <dd className="font-medium">{values.name}</dd>
                    </div>
                    <div>
                      <dt className="text-xs text-slate-500">Code</dt>
                      <dd className="font-medium">{values.code.toUpperCase()}</dd>
                    </div>
                    <div>
                      <dt className="text-xs text-slate-500">Legal Name</dt>
                      <dd className="font-medium">{values.legal_name}</dd>
                    </div>
                    <div>
                      <dt className="text-xs text-slate-500">Tax ID / GSTIN</dt>
                      <dd className="font-medium">{values.tax_id || "—"}</dd>
                    </div>
                    <div>
                      <dt className="text-xs text-slate-500">Accounting &amp; Prefix</dt>
                      <dd className="font-medium">
                        {values.accounting_method} / {values.invoice_prefix}-
                        {values.next_invoice_number}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-xs text-slate-500">Maker-Checker</dt>
                      <dd className="font-medium">
                        {values.require_maker_checker ? "Enabled" : "Disabled"}
                      </dd>
                    </div>
                  </dl>
                </div>

                {errorMessage && (
                  <p className="rounded-md border border-red-200 bg-red-50 p-3 text-xs text-red-700">
                    {errorMessage}
                  </p>
                )}

                <div className="flex justify-between">
                  <Button type="button" variant="outline" onClick={() => setStep(2)}>
                    Back
                  </Button>
                  <Button type="submit" disabled={createCompanyMutation.isPending}>
                    {createCompanyMutation.isPending ? "Creating company..." : "Create Company"}
                  </Button>
                </div>
              </div>
            )}
          </form>
        </CardContent>
      </Card>
    </div>
  );
}
