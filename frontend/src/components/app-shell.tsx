"use client";

import { useQuery } from "@tanstack/react-query";
import {
  AlertCircle,
  ArrowDownLeft,
  ArrowUpRight,
  BarChart3,
  BookOpenCheck,
  Briefcase,
  Building2,
  CheckCircle2,
  CheckSquare,
  ClipboardList,
  FileSpreadsheet,
  FileText,
  History,
  Landmark,
  LayoutDashboard,
  LogOut,
  Menu,
  Moon,
  PackagePlus,
  Percent,
  PlugZap,
  PlusCircle,
  ReceiptIndianRupee,
  Settings,
  ShieldCheck,
  Sun,
  UserCheck,
  Users,
  X,
} from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { type ComponentType, type ReactNode, useState } from "react";

import { useTheme } from "@/components/providers";
import { Button } from "@/components/ui/button";
import { fetchBackendHealth } from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";
import { cn } from "@/lib/utils";
import { FRONTEND_MODULES, type ModuleGroup } from "@/modules/registry";

const MODULE_ICONS: Record<string, ComponentType<{ className?: string }>> = {
  dashboard: LayoutDashboard,
  sales: ArrowUpRight,
  purchases: ArrowDownLeft,
  documents: FileText,
  reconciliation: Landmark,
  journals: BookOpenCheck,
  "work-orders": Briefcase,
  receivables: ReceiptIndianRupee,
  payables: ClipboardList,
  gst: FileSpreadsheet,
  tds: Percent,
  payroll: Users,
  "material-indent": PackagePlus,
  approvals: CheckSquare,
  integrations: PlugZap,
  reports: BarChart3,
  "audit-logs": History,
  settings: Settings,
};

const GROUP_ORDER: ModuleGroup[] = [
  "Overview",
  "Accounting & Operations",
  "Compliance & People",
  "Governance",
];

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { theme, toggleTheme } = useTheme();
  const [mobileOpen, setMobileOpen] = useState(false);
  const { user, organizations, activeOrganizationId, setActiveOrganizationId, signOut } = useAuth();
  const healthQuery = useQuery({
    queryKey: ["backend-health"],
    queryFn: fetchBackendHealth,
    refetchInterval: 60_000,
  });

  const activeModule = FRONTEND_MODULES.find(
    (m) => pathname === m.href || pathname.startsWith(`${m.href}/`),
  );

  const handleSignOut = async () => {
    await signOut();
    router.push("/login");
  };

  const sidebarBody = (
    <div className="flex h-full flex-col bg-[var(--card)] text-[var(--foreground)]">
      <div className="flex items-center justify-between border-b border-[var(--border)] px-5 py-4">
        <Link href="/dashboard" className="flex items-center gap-2.5">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-[var(--accent)] text-sm font-bold text-white shadow-sm">
            FP
          </div>
          <div>
            <p className="text-sm leading-none font-semibold tracking-tight">FinPilot AI</p>
            <p className="mt-1 text-[11px] text-[var(--muted-foreground)]">Finance Control Plane</p>
          </div>
        </Link>
        <button
          type="button"
          onClick={() => setMobileOpen(false)}
          className="rounded-md p-1 text-[var(--muted-foreground)] hover:bg-[var(--muted)] lg:hidden"
          aria-label="Close navigation menu"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className="border-b border-[var(--border)] p-3">
        <div className="flex items-center justify-between text-[11px] font-medium tracking-wider text-[var(--muted-foreground)] uppercase">
          <span className="flex items-center gap-1.5">
            <Building2 className="h-3.5 w-3.5" />
            Tenant
          </span>
          <Link
            href="/onboarding/organization"
            className="inline-flex items-center gap-1 text-[var(--accent)] hover:opacity-80"
          >
            <PlusCircle className="h-3 w-3" />
            New
          </Link>
        </div>
        {organizations.length > 0 ? (
          <select
            aria-label="Active Organization"
            value={activeOrganizationId ?? ""}
            onChange={(e) => setActiveOrganizationId(e.target.value)}
            className="mt-2 h-8 w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-2 text-xs font-medium text-[var(--foreground)] focus:ring-2 focus:ring-[var(--ring)] focus:outline-none"
          >
            {organizations.map((org) => (
              <option key={org.organization_id} value={org.organization_id}>
                {org.organization_name} ({org.role})
              </option>
            ))}
          </select>
        ) : (
          <p className="mt-2 text-xs text-[var(--muted-foreground)]">
            {user ? "No organization yet." : "Sign in to select tenant."}
          </p>
        )}
      </div>

      <nav className="flex-1 space-y-5 overflow-y-auto px-3 py-4" aria-label="Primary modules">
        {GROUP_ORDER.map((group) => {
          const items = FRONTEND_MODULES.filter((m) => m.group === group);
          return (
            <div key={group} className="space-y-1">
              <p className="px-2.5 text-[10px] font-semibold tracking-wider text-[var(--muted-foreground)] uppercase">
                {group}
              </p>
              {items.map((mod) => {
                const active =
                  pathname === mod.href ||
                  pathname.startsWith(`${mod.href}/`) ||
                  (mod.slug === "documents" && pathname === "/invoices");
                const Icon = MODULE_ICONS[mod.slug] ?? FileText;
                return (
                  <Link
                    key={mod.slug}
                    href={mod.href}
                    onClick={() => setMobileOpen(false)}
                    className={cn(
                      "flex items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-[13px] font-medium transition-all duration-150",
                      active
                        ? "bg-[var(--primary)] text-[var(--primary-foreground)] shadow-xs"
                        : "text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)]",
                    )}
                  >
                    <Icon className="h-3.5 w-3.5 shrink-0 opacity-85" />
                    <span className="truncate">{mod.label}</span>
                  </Link>
                );
              })}
            </div>
          );
        })}
      </nav>

      <div className="space-y-2 border-t border-[var(--border)] p-4 text-xs text-[var(--muted-foreground)]">
        <div className="flex items-center gap-2">
          {healthQuery.isSuccess ? (
            <>
              <CheckCircle2 className="h-3.5 w-3.5 text-emerald-500" />
              <span className="text-emerald-600 dark:text-emerald-400">
                API Online ({healthQuery.data.version})
              </span>
            </>
          ) : healthQuery.isError ? (
            <>
              <AlertCircle className="h-3.5 w-3.5 text-amber-500" />
              <span className="text-amber-600 dark:text-amber-400">API Offline</span>
            </>
          ) : (
            <span>Checking API...</span>
          )}
        </div>
        {user && (
          <div className="flex items-center justify-between pt-1">
            <span className="truncate font-medium text-[var(--foreground)]" title={user.email}>
              {user.full_name}
            </span>
            <button
              type="button"
              onClick={handleSignOut}
              className="inline-flex items-center gap-1 text-[var(--muted-foreground)] transition hover:text-[var(--foreground)]"
            >
              <LogOut className="h-3.5 w-3.5" />
              Out
            </button>
          </div>
        )}
      </div>
    </div>
  );

  return (
    <div className="flex min-h-screen bg-[var(--background)] text-[var(--foreground)] transition-colors duration-200">
      <aside className="hidden w-64 shrink-0 border-r border-[var(--border)] lg:block">
        <div className="sticky top-0 h-screen">{sidebarBody}</div>
      </aside>

      {mobileOpen && (
        <div className="fixed inset-0 z-50 flex lg:hidden">
          <button
            type="button"
            aria-label="Dismiss navigation backdrop"
            className="fixed inset-0 bg-slate-950/40 backdrop-blur-[1px]"
            onClick={() => setMobileOpen(false)}
          />
          <aside className="relative z-10 w-64 border-r border-[var(--border)]">
            {sidebarBody}
          </aside>
        </div>
      )}

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex h-14 items-center justify-between border-b border-[var(--border)] bg-[var(--card)]/90 px-4 backdrop-blur-md sm:px-6">
          <div className="flex items-center gap-3">
            <button
              type="button"
              onClick={() => setMobileOpen(true)}
              className="rounded-md border border-[var(--border)] p-1.5 text-[var(--muted-foreground)] hover:bg-[var(--muted)] lg:hidden"
              aria-label="Open navigation menu"
            >
              <Menu className="h-4 w-4" />
            </button>
            <div className="flex items-center gap-2 text-xs font-medium text-[var(--muted-foreground)] sm:text-sm">
              <ShieldCheck className="h-4 w-4 text-[var(--accent)]" />
              <span className="hidden sm:inline">FinPilot AI</span>
              {activeModule && (
                <>
                  <span className="hidden text-[var(--border)] sm:inline">/</span>
                  <span className="font-semibold text-[var(--foreground)]">
                    {activeModule.label}
                  </span>
                </>
              )}
            </div>
          </div>
          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={toggleTheme}
              aria-label="Toggle color theme"
              className="gap-1.5"
            >
              {theme === "dark" ? (
                <Sun className="h-3.5 w-3.5" />
              ) : (
                <Moon className="h-3.5 w-3.5" />
              )}
              <span className="hidden sm:inline">{theme === "dark" ? "Light" : "Dark"}</span>
            </Button>

            {user ? (
              <div className="flex items-center gap-2">
                <Link href="/settings/team" className="hidden sm:inline-flex">
                  <Button variant="outline" size="sm">
                    Team
                  </Button>
                </Link>
                <Link href="/settings/roles" className="hidden sm:inline-flex">
                  <Button variant="outline" size="sm">
                    Roles
                  </Button>
                </Link>
                <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/10 px-3 py-1 text-xs font-medium text-emerald-700 dark:text-emerald-300">
                  <UserCheck className="h-3.5 w-3.5" />
                  <span className="max-w-[140px] truncate">{user.email}</span>
                </span>
              </div>
            ) : (
              <div className="flex items-center gap-2">
                <Link href="/login">
                  <Button variant="outline" size="sm">
                    Sign In
                  </Button>
                </Link>
                <Link href="/register">
                  <Button size="sm">Create Account</Button>
                </Link>
              </div>
            )}
          </div>
        </header>
        <main className="mx-auto w-full max-w-[1440px] flex-1 p-4 sm:p-6">{children}</main>
      </div>
    </div>
  );
}
