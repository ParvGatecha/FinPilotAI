"use client";

import { AlertCircle, Inbox, type LucideIcon } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

export function PageHeader({
  title,
  description,
  actions,
}: {
  title: string;
  description: string;
  actions?: ReactNode;
}) {
  return (
    <div className="flex flex-col gap-3 border-b border-slate-200 pb-4 sm:flex-row sm:items-center sm:justify-between">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-slate-900">{title}</h1>
        <p className="mt-1 text-sm text-slate-600">{description}</p>
      </div>
      {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
    </div>
  );
}

export function StatCard({
  label,
  value,
  subtext,
  icon: Icon,
  href,
  tone = "default",
}: {
  label: string;
  value: string;
  subtext: string;
  icon: LucideIcon;
  href?: string;
  tone?: "default" | "success" | "warning" | "danger";
}) {
  const valueTone = {
    default: "text-slate-900",
    success: "text-emerald-700",
    warning: "text-amber-700",
    danger: "text-rose-700",
  }[tone];

  const card = (
    <Card className="transition-all duration-150 hover:border-slate-300 hover:shadow-sm">
      <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
        <CardDescription className="text-xs font-medium tracking-wide uppercase">
          {label}
        </CardDescription>
        <Icon className="h-4 w-4 text-slate-400" />
      </CardHeader>
      <CardContent>
        <div className={`text-2xl font-semibold tracking-tight ${valueTone}`}>{value}</div>
        <p className="mt-1 text-xs text-slate-500">{subtext}</p>
      </CardContent>
    </Card>
  );

  return href ? (
    <Link href={href} className="block">
      {card}
    </Link>
  ) : (
    card
  );
}

export function StatePanel({
  mode,
  title,
  description,
  action,
}: {
  mode: "loading" | "empty" | "error";
  title: string;
  description: string;
  action?: ReactNode;
}) {
  if (mode === "loading") {
    return (
      <div className="grid gap-4 md:grid-cols-3">
        {[1, 2, 3, 4, 5, 6].map((n) => (
          <div
            key={n}
            className="h-28 animate-pulse rounded-xl border border-slate-200 bg-white p-5"
          />
        ))}
      </div>
    );
  }

  return (
    <Card>
      <CardHeader className="items-center py-10 text-center">
        {mode === "error" ? (
          <AlertCircle className="h-7 w-7 text-rose-600" />
        ) : (
          <Inbox className="h-7 w-7 text-slate-400" />
        )}
        <CardTitle className="mt-2">{title}</CardTitle>
        <CardDescription className="max-w-md">{description}</CardDescription>
        {action ? <div className="mt-4">{action}</div> : null}
      </CardHeader>
    </Card>
  );
}

export function CashflowBarChart({
  series,
}: {
  series: { period: string; sales: number; purchases: number }[];
}) {
  if (series.length === 0) {
    return (
      <div className="flex h-48 flex-col items-center justify-center rounded-lg border border-dashed border-slate-200 text-center">
        <p className="text-xs font-medium text-slate-700">No monthly voucher data yet</p>
        <p className="mt-1 text-xs text-slate-500">
          Sync Tally Sales/Purchase vouchers or approve invoices to populate cashflow trends.
        </p>
      </div>
    );
  }

  const maxVal = Math.max(
    1,
    ...series.flatMap((d) => [Math.max(0, d.sales), Math.max(0, d.purchases)]),
  );

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-end gap-4 text-xs text-slate-600">
        <span className="inline-flex items-center gap-1.5">
          <span className="h-2.5 w-2.5 rounded-xs bg-indigo-600" />
          Sales
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="h-2.5 w-2.5 rounded-xs bg-slate-400" />
          Purchases
        </span>
      </div>
      <div className="flex h-44 items-end gap-3 border-b border-slate-200 px-2 pb-2">
        {series.map((d) => {
          const sHeight = Math.max(4, Math.round((Math.max(0, d.sales) / maxVal) * 136));
          const pHeight = Math.max(4, Math.round((Math.max(0, d.purchases) / maxVal) * 136));
          return (
            <div key={d.period} className="flex flex-1 flex-col items-center gap-1.5">
              <div className="flex w-full items-end justify-center gap-1.5">
                <div
                  className="w-4 rounded-t bg-indigo-600 transition-all duration-300 sm:w-5"
                  style={{ height: `${sHeight}px` }}
                  title={`Sales: INR ${d.sales.toLocaleString("en-IN")}`}
                />
                <div
                  className="w-4 rounded-t bg-slate-400 transition-all duration-300 sm:w-5"
                  style={{ height: `${pHeight}px` }}
                  title={`Purchases: INR ${d.purchases.toLocaleString("en-IN")}`}
                />
              </div>
              <span className="text-[11px] font-medium text-slate-500">{d.period}</span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function ActionLinkButton({ href, label }: { href: string; label: string }) {
  return (
    <Link href={href}>
      <Button size="sm" variant="outline">
        {label}
      </Button>
    </Link>
  );
}
