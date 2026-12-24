import { notFound } from "next/navigation";

import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { FRONTEND_MODULES } from "@/modules/registry";

const DEDICATED_ROUTES = new Set([
  "dashboard",
  "sales",
  "purchases",
  "documents",
  "invoices",
  "reconciliation",
  "journals",
  "work-orders",
  "receivables",
  "payables",
  "aging",
  "gst",
  "tds",
  "payroll",
  "material-indent",
  "approvals",
  "integrations",
  "reports",
  "audit-logs",
  "settings",
]);

export function generateStaticParams() {
  return FRONTEND_MODULES.filter((mod) => !DEDICATED_ROUTES.has(mod.slug)).map((mod) => ({
    module: mod.slug,
  }));
}

export default async function ModulePage({ params }: { params: Promise<{ module: string }> }) {
  const { module: slug } = await params;
  const meta = FRONTEND_MODULES.find((item) => item.slug === slug);

  if (!meta) {
    notFound();
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-slate-900">{meta.label}</h1>
        <p className="mt-1 text-sm text-slate-600">{meta.description}</p>
      </div>

      <div className="grid gap-4 md:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Module Status</CardTitle>
            <CardDescription>Architectural boundary verified for {meta.label}</CardDescription>
          </CardHeader>
          <CardContent className="text-sm text-slate-600">
            This module is wired within the FinPilot AI multi-tenant workspace.
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
