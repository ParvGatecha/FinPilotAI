"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  Clock,
  Download,
  Edit3,
  FileSpreadsheet,
  Laptop,
  Mail,
  Play,
  Plus,
  RefreshCw,
  Save,
  ShieldCheck,
  Sparkles,
  Upload,
  UserCheck,
  X,
} from "lucide-react";
import { useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  apiFetch,
  downloadPayrollReport,
  downloadPayslipPdf,
  downloadSampleAttendanceFile,
  downloadSampleEmployeesFile,
  type PayrollDashboardData,
  type PayrollEmployeeItem,
  type PayrollPayslipItem,
  uploadPayrollAttendanceFile,
  uploadPayrollEmployeesFile,
  uploadPayrollPacketPdf,
} from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";
import { clientEnv } from "@/lib/env";

type TabMode = "runs" | "employees" | "attendance";
type CurrencyMode = "USD" | "INR";

function formatMoney(amount: number | string, currency: CurrencyMode): string {
  const num = Number(amount || 0);
  const symbol = currency === "USD" ? "$" : "₹";
  const locale = currency === "USD" ? "en-US" : "en-IN";
  return `${symbol}${num.toLocaleString(locale, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
}

export function PayrollWorkspace() {
  const queryClient = useQueryClient();
  const { accessToken, activeOrganizationId } = useAuth();
  const [tab, setTab] = useState<TabMode>("runs");
  const [currency, setCurrency] = useState<CurrencyMode>("USD");
  const [payPeriod, setPayPeriod] = useState(() => new Date().toISOString().slice(0, 7));
  const [statusBanner, setStatusBanner] = useState<string | null>(null);

  // New employee onboarding state
  const [empCode, setEmpCode] = useState("US-107");
  const [fullName, setFullName] = useState("Jordan Miller");
  const [email, setEmail] = useState("jordan.miller@usclient-demo.com");
  const [department, setDepartment] = useState("Engineering");
  const [designation, setDesignation] = useState("Staff Engineer");
  const [workMode, setWorkMode] = useState<"wfh" | "wfo" | "hybrid">("wfh");
  const [joiningDate, setJoiningDate] = useState(
    () => `${new Date().toISOString().slice(0, 7)}-01`,
  );
  const [basicSalary, setBasicSalary] = useState("8000");
  const [hraAmount, setHraAmount] = useState("500");
  const [specialAllow, setSpecialAllow] = useState("400");
  const [otherAllow, setOtherAllow] = useState("200");
  const [taxRatePct, setTaxRatePct] = useState("15");
  const [pfRatePct, setPfRatePct] = useState("6");
  const [esiRatePct, setEsiRatePct] = useState("0");
  const [fixedDed, setFixedDed] = useState("150");
  const [ptState, setPtState] = useState("TX");

  // Inline Employee Salary & Tax Editor state
  const [editingEmp, setEditingEmp] = useState<PayrollEmployeeItem | null>(null);
  const [empDraft, setEmpDraft] = useState<Record<string, string | boolean>>({});

  // Inline Payslip Component & Tax Editor state
  const [editingSlip, setEditingSlip] = useState<PayrollPayslipItem | null>(null);
  const [slipDraft, setSlipDraft] = useState<Record<string, string>>({});

  // Attendance, PDF/Excel/CSV upload, Time Tracker state
  const [empFile, setEmpFile] = useState<File | null>(null);
  const [attFile, setAttFile] = useState<File | null>(null);
  const [packetPdfFile, setPacketPdfFile] = useState<File | null>(null);
  const [corrEmpId, setCorrEmpId] = useState("");
  const [corrDate, setCorrDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [corrStatus, setCorrStatus] = useState("present");
  const [corrWorkMode, setCorrWorkMode] = useState<"wfh" | "wfo" | "hybrid">("wfh");
  const [corrHours, setCorrHours] = useState("8.5");

  const [trackerProvider, setTrackerProvider] = useState("clockify");
  const [trackerWorkspaceId, setTrackerWorkspaceId] = useState("us-remote-ops-01");
  const [trackerApiUrl, setTrackerApiUrl] = useState("");
  const [trackerApiKey, setTrackerApiKey] = useState("");
  const [trackerWfhTag, setTrackerWfhTag] = useState("remote");

  const dashQuery = useQuery({
    queryKey: ["payroll-dashboard", activeOrganizationId],
    queryFn: () =>
      apiFetch<PayrollDashboardData>("/api/v1/payroll/dashboard", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  useEffect(() => {
    const tracker = dashQuery.data?.time_tracker_config;
    if (!tracker) return;
    setTrackerProvider(tracker.provider);
    setTrackerWorkspaceId(tracker.workspace_id ?? "");
    setTrackerApiUrl(tracker.api_base_url ?? "");
    setTrackerWfhTag(tracker.default_wfh_tag);
  }, [dashQuery.data?.time_tracker_config]);

  const invalidate = async () => {
    await queryClient.invalidateQueries({ queryKey: ["payroll-dashboard", activeOrganizationId] });
  };

  const demoSeedMutation = useMutation({
    mutationFn: (preset: "us" | "frontier" = "us") =>
      apiFetch<{
        employees_created: number;
        attendance_records_seeded: number;
        leave_requests_seeded: number;
        pay_period: string;
      }>(`/api/v1/payroll/demo-seed?pay_period=${encodeURIComponent(payPeriod)}&preset=${preset}`, {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    onSuccess: async (res) => {
      setCurrency("USD");
      setPayPeriod(res.pay_period);
      setStatusBanner(
        `Loaded Payroll Demo Data (${res.pay_period}): ${res.employees_created} new employee(s), ${res.attendance_records_seeded} attendance log(s), synced to Team with editable payroll run ready.`,
      );
      await invalidate();
    },
  });

  const uploadPacketPdfMutation = useMutation({
    mutationFn: async () => {
      if (!accessToken || !activeOrganizationId || !packetPdfFile) return null;
      return uploadPayrollPacketPdf({
        token: accessToken,
        organizationId: activeOrganizationId,
        file: packetPdfFile,
      });
    },
    onSuccess: async (res) => {
      if (!res) return;
      const fname = packetPdfFile?.name ?? "Payroll Packet PDF";
      setPacketPdfFile(null);
      setCurrency("USD");
      setPayPeriod(res.pay_period);
      setStatusBanner(
        `Parsed ${fname} (${res.pay_period}): ${res.employees_created} new employee(s), ${res.attendance_records_seeded} attendance row(s), and editable payslips generated & synced to Team.`,
      );
      await invalidate();
    },
  });

  const createEmpMutation = useMutation({
    mutationFn: () =>
      apiFetch("/api/v1/payroll/employees", {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: {
          employee_code: empCode,
          full_name: fullName,
          email,
          department,
          designation,
          work_mode: workMode,
          joining_date: joiningDate,
          basic_salary: Number(basicSalary),
          hra_amount: Number(hraAmount || 0),
          special_allowance: Number(specialAllow || 0),
          other_allowances: Number(otherAllow || 0),
          other_fixed_deductions: Number(fixedDed || 0),
          tax_rate_percent: Number(taxRatePct || 0),
          pf_enabled: Number(pfRatePct || 0) > 0,
          pf_employee_rate_percent: Number(pfRatePct || 0),
          pf_employer_rate_percent: Number(pfRatePct || 0),
          pf_restrict_to_ceiling: false,
          esi_enabled: Number(esiRatePct || 0) > 0,
          esi_employee_rate_percent: Number(esiRatePct || 0),
          esi_employer_rate_percent: Number(esiRatePct || 0) * 2,
          pt_enabled: true,
          pt_state: ptState || "TX",
          pt_monthly_override: 0,
        },
      }),
    onSuccess: async () => {
      setStatusBanner(`Employee ${fullName} (${empCode}) onboarded cleanly.`);
      await invalidate();
    },
  });

  const updateEmpMutation = useMutation({
    mutationFn: () => {
      if (!editingEmp) throw new Error("No employee selected");
      return apiFetch(`/api/v1/payroll/employees/${editingEmp.id}`, {
        method: "PATCH",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: {
          full_name: String(empDraft.full_name ?? editingEmp.full_name),
          department: String(empDraft.department ?? "") || null,
          designation: String(empDraft.designation ?? "") || null,
          work_mode: String(empDraft.work_mode ?? editingEmp.work_mode),
          basic_salary: Number(empDraft.basic_salary),
          hra_amount: Number(empDraft.hra_amount),
          special_allowance: Number(empDraft.special_allowance),
          other_allowances: Number(empDraft.other_allowances),
          other_fixed_deductions: Number(empDraft.other_fixed_deductions),
          tax_rate_percent: Number(empDraft.tax_rate_percent),
          pf_enabled: Boolean(empDraft.pf_enabled),
          pf_employee_rate_percent: Number(empDraft.pf_employee_rate_percent),
          pf_employer_rate_percent: Number(empDraft.pf_employer_rate_percent),
          pf_wage_ceiling: Number(empDraft.pf_wage_ceiling),
          pf_restrict_to_ceiling: Boolean(empDraft.pf_restrict_to_ceiling),
          esi_enabled: Boolean(empDraft.esi_enabled),
          esi_employee_rate_percent: Number(empDraft.esi_employee_rate_percent),
          esi_employer_rate_percent: Number(empDraft.esi_employer_rate_percent),
          esi_gross_ceiling: Number(empDraft.esi_gross_ceiling),
          pt_enabled: Boolean(empDraft.pt_enabled),
          pt_state: String(empDraft.pt_state ?? editingEmp.pt_state),
          pt_monthly_override:
            String(empDraft.pt_monthly_override ?? "").trim() !== ""
              ? Number(empDraft.pt_monthly_override)
              : null,
        },
      });
    },
    onSuccess: async () => {
      const code = editingEmp?.employee_code;
      setEditingEmp(null);
      setStatusBanner(
        `Saved updated salary components & tax rules for ${code}. Click Prepare Monthly Payroll to generate an updated run, or edit an existing run's payslip directly.`,
      );
      await invalidate();
    },
  });

  const updateSlipMutation = useMutation({
    mutationFn: () => {
      if (!editingSlip) throw new Error("No payslip selected");
      return apiFetch(`/api/v1/payroll/payslips/${editingSlip.id}`, {
        method: "PATCH",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: {
          payable_days: Number(slipDraft.payable_days),
          basic_earned: Number(slipDraft.basic_earned),
          hra_earned: Number(slipDraft.hra_earned),
          special_allowance_earned: Number(slipDraft.special_allowance_earned),
          other_allowances_earned: Number(slipDraft.other_allowances_earned),
          pf_employee: Number(slipDraft.pf_employee),
          pf_employer: Number(slipDraft.pf_employer),
          esi_employee: Number(slipDraft.esi_employee),
          esi_employer: Number(slipDraft.esi_employer),
          professional_tax: Number(slipDraft.professional_tax),
          other_deductions: Number(slipDraft.other_deductions),
          override_reason: slipDraft.override_reason || "Live adjustment during review",
        },
      });
    },
    onSuccess: async () => {
      const empCodeSaved = editingSlip?.employee_code;
      setEditingSlip(null);
      setStatusBanner(
        `Updated payslip components & taxes for ${empCodeSaved}; run totals and salary voucher preview recalculated.`,
      );
      await invalidate();
    },
  });

  const runPayrollMutation = useMutation({
    mutationFn: () =>
      apiFetch("/api/v1/payroll/runs", {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: { pay_period: payPeriod, submit_for_approval: true },
      }),
    onSuccess: async () => {
      setStatusBanner(`Calculated monthly payroll run for ${payPeriod}.`);
      await invalidate();
    },
  });

  const reviewerApproveMutation = useMutation({
    mutationFn: (runId: string) =>
      apiFetch(`/api/v1/payroll/runs/${runId}/reviewer-approve`, {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: { comment: "Attendance, components, and tax withholdings verified." },
      }),
    onSuccess: invalidate,
  });

  const checkerApproveMutation = useMutation({
    mutationFn: (runId: string) =>
      fetch(`${clientEnv.NEXT_PUBLIC_API_URL}/api/v1/payroll/runs/${runId}/checker-approve`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${accessToken ?? ""}`,
          "X-Organization-ID": activeOrganizationId ?? "",
          "Idempotency-Key": `pay-chk-${runId}`,
        },
        body: JSON.stringify({ comment: "Approved for Salary Voucher disbursement." }),
      }).then((r) => {
        if (!r.ok) throw new Error("Checker approval failed");
        return r.json();
      }),
    onSuccess: invalidate,
  });

  const notifyMutation = useMutation({
    mutationFn: (runId: string) =>
      apiFetch(`/api/v1/payroll/runs/${runId}/notify-payslips`, {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: { channel: "email" },
      }),
    onSuccess: async () => {
      setStatusBanner("Payslip notifications queued cleanly.");
      await invalidate();
    },
  });

  const uploadEmpMutation = useMutation({
    mutationFn: async () => {
      if (!accessToken || !activeOrganizationId || !empFile) return;
      return uploadPayrollEmployeesFile({
        token: accessToken,
        organizationId: activeOrganizationId,
        file: empFile,
      });
    },
    onSuccess: async (rows) => {
      const count = Array.isArray(rows) ? rows.length : 0;
      const name = empFile?.name ?? "employee sheet";
      setEmpFile(null);
      setStatusBanner(`Imported / updated ${count} employee(s) from ${name}.`);
      await invalidate();
    },
  });

  const uploadAttMutation = useMutation({
    mutationFn: async () => {
      if (!accessToken || !activeOrganizationId || !attFile) return;
      return uploadPayrollAttendanceFile({
        token: accessToken,
        organizationId: activeOrganizationId,
        file: attFile,
      });
    },
    onSuccess: async (rows) => {
      const count = Array.isArray(rows) ? rows.length : 0;
      const name = attFile?.name ?? "timesheet";
      setAttFile(null);
      setStatusBanner(`Imported ${count} attendance log(s) from ${name}.`);
      await invalidate();
    },
  });

  const saveTrackerMutation = useMutation({
    mutationFn: () =>
      apiFetch("/api/v1/payroll/time-tracker/config", {
        method: "PUT",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: {
          provider: trackerProvider,
          is_enabled: true,
          workspace_id: trackerWorkspaceId.trim() || null,
          api_base_url: trackerApiUrl.trim() || null,
          api_key: trackerApiKey.trim() || null,
          default_wfh_tag: trackerWfhTag.trim() || "remote",
        },
      }),
    onSuccess: async () => {
      setTrackerApiKey("");
      setStatusBanner(`Saved ${trackerProvider} time-tracking integration settings.`);
      await invalidate();
    },
  });

  const syncTrackerMutation = useMutation({
    mutationFn: () =>
      apiFetch<unknown[]>("/api/v1/payroll/time-tracker/sync", {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: { to_date: corrDate },
      }),
    onSuccess: async (rows) => {
      setStatusBanner(
        `Synced ${Array.isArray(rows) ? rows.length : 0} WFH/WFO log(s) from ${trackerProvider}.`,
      );
      await invalidate();
    },
  });

  const correctAttMutation = useMutation({
    mutationFn: () =>
      apiFetch("/api/v1/payroll/attendance/correct", {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: {
          employee_id: corrEmpId || dashQuery.data?.employees[0]?.id,
          attendance_date: corrDate,
          status: corrStatus,
          work_mode: corrWorkMode,
          hours_worked: Number(corrHours || 8),
          remarks: `HR override (${corrWorkMode.toUpperCase()})`,
        },
      }),
    onSuccess: async () => {
      setStatusBanner(`Updated attendance entry for ${corrDate} (${corrWorkMode.toUpperCase()}).`);
      await invalidate();
    },
  });

  const decideLeaveMutation = useMutation({
    mutationFn: ({ leaveId, approve }: { leaveId: string; approve: boolean }) =>
      apiFetch(`/api/v1/payroll/leaves/${leaveId}/decision`, {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: { approve },
      }),
    onSuccess: invalidate,
  });

  const initiateKycMutation = useMutation({
    mutationFn: (empId: string) =>
      apiFetch(`/api/v1/payroll/employees/${empId}/kyc/digilocker/initiate`, {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: { redirect_uri: `${window.location.origin}/payroll` },
      }),
  });

  const handleDownloadReport = async (runId: string, format: "pdf" | "xlsx") => {
    if (!accessToken || !activeOrganizationId) return;
    const blob = await downloadPayrollReport({
      token: accessToken,
      organizationId: activeOrganizationId,
      runId,
      format,
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `payroll_${runId.slice(0, 6)}.${format}`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const handleDownloadPayslip = async (payslipId: string, code: string, period: string) => {
    if (!accessToken || !activeOrganizationId) return;
    const blob = await downloadPayslipPdf({
      token: accessToken,
      organizationId: activeOrganizationId,
      payslipId,
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `payslip_${code}_${period}.pdf`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const handleDownloadSampleEmployees = async (format: "csv" | "xlsx") => {
    if (!accessToken || !activeOrganizationId) return;
    const blob = await downloadSampleEmployeesFile({
      token: accessToken,
      organizationId: activeOrganizationId,
      format,
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `us_employees_roster.${format}`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const handleDownloadSample = async (format: "csv" | "xlsx" | "pdf") => {
    if (!accessToken || !activeOrganizationId) return;
    const blob = await downloadSampleAttendanceFile({
      token: accessToken,
      organizationId: activeOrganizationId,
      format,
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `sample_timesheet.${format}`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const openEditEmployee = (emp: PayrollEmployeeItem) => {
    setEditingEmp(emp);
    setEmpDraft({
      full_name: emp.full_name,
      department: emp.department ?? "",
      designation: emp.designation ?? "",
      work_mode: emp.work_mode ?? "hybrid",
      basic_salary: String(Number(emp.basic_salary)),
      hra_amount: String(Number(emp.hra_amount)),
      special_allowance: String(Number(emp.special_allowance)),
      other_allowances: String(Number(emp.other_allowances)),
      other_fixed_deductions: String(Number(emp.other_fixed_deductions)),
      tax_rate_percent: String(Number(emp.tax_rate_percent ?? 0)),
      pf_enabled: emp.pf_enabled,
      pf_employee_rate_percent: String(Number(emp.pf_employee_rate_percent)),
      pf_employer_rate_percent: String(Number(emp.pf_employer_rate_percent)),
      pf_wage_ceiling: String(Number(emp.pf_wage_ceiling)),
      pf_restrict_to_ceiling: emp.pf_restrict_to_ceiling,
      esi_enabled: emp.esi_enabled,
      esi_employee_rate_percent: String(Number(emp.esi_employee_rate_percent)),
      esi_employer_rate_percent: String(Number(emp.esi_employer_rate_percent)),
      esi_gross_ceiling: String(Number(emp.esi_gross_ceiling)),
      pt_enabled: emp.pt_enabled,
      pt_state: emp.pt_state,
      pt_monthly_override:
        emp.pt_monthly_override !== null ? String(Number(emp.pt_monthly_override)) : "",
    });
  };

  const openEditPayslip = (slip: PayrollPayslipItem) => {
    setEditingSlip(slip);
    setSlipDraft({
      payable_days: String(Number(slip.payable_days)),
      basic_earned: String(Number(slip.basic_earned)),
      hra_earned: String(Number(slip.hra_earned)),
      special_allowance_earned: String(Number(slip.special_allowance_earned)),
      other_allowances_earned: String(Number(slip.other_allowances_earned)),
      pf_employee: String(Number(slip.pf_employee)),
      pf_employer: String(Number(slip.pf_employer)),
      esi_employee: String(Number(slip.esi_employee)),
      esi_employer: String(Number(slip.esi_employer)),
      professional_tax: String(Number(slip.professional_tax)),
      other_deductions: String(Number(slip.other_deductions)),
      override_reason: "",
    });
  };

  const dash = dashQuery.data;
  const latestRun = dash?.runs[0];
  const employees = dash?.employees ?? [];
  const wfhCount = employees.filter((e) => e.work_mode === "wfh").length;
  const wfoCount = employees.filter((e) => e.work_mode === "wfo").length;
  const hybridCount = employees.filter((e) => e.work_mode === "hybrid").length;

  const activeError =
    dashQuery.error ??
    demoSeedMutation.error ??
    runPayrollMutation.error ??
    createEmpMutation.error ??
    updateEmpMutation.error ??
    uploadEmpMutation.error ??
    uploadPacketPdfMutation.error ??
    updateSlipMutation.error ??
    uploadAttMutation.error ??
    syncTrackerMutation.error ??
    initiateKycMutation.error;
  const errMsg = activeError instanceof Error ? activeError.message : null;

  const liveDraftGross = editingSlip
    ? Number(slipDraft.basic_earned || 0) +
      Number(slipDraft.hra_earned || 0) +
      Number(slipDraft.special_allowance_earned || 0) +
      Number(slipDraft.other_allowances_earned || 0)
    : 0;
  const liveDraftDed = editingSlip
    ? Number(slipDraft.pf_employee || 0) +
      Number(slipDraft.esi_employee || 0) +
      Number(slipDraft.professional_tax || 0) +
      Number(slipDraft.other_deductions || 0)
    : 0;

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
            Payroll Automation &amp; Hybrid Workforce Time Tracking
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Fully editable salary components &amp; taxes, CSV/Excel/PDF &amp; Time-Tracker WFH/WFO
            attendance intake, automated payslips, and ledger journal posting.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded-md border border-slate-200 bg-white p-0.5 text-xs">
            {(["USD", "INR"] as const).map((curr) => (
              <button
                key={curr}
                type="button"
                onClick={() => setCurrency(curr)}
                className={`rounded px-2.5 py-1 font-medium ${
                  currency === curr
                    ? "bg-slate-900 text-white"
                    : "text-slate-600 hover:text-slate-900"
                }`}
              >
                {curr === "USD" ? "$ USD" : "₹ INR"}
              </button>
            ))}
          </div>
          <Button
            variant="outline"
            size="sm"
            onClick={() => demoSeedMutation.mutate("us")}
            disabled={demoSeedMutation.isPending}
          >
            <Sparkles className="mr-1.5 h-3.5 w-3.5 text-amber-600" />
            {demoSeedMutation.isPending ? "Loading..." : "Load US Demo Data"}
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={() => demoSeedMutation.mutate("frontier")}
            disabled={demoSeedMutation.isPending}
          >
            <FileSpreadsheet className="mr-1.5 h-3.5 w-3.5 text-indigo-600" />
            Load Frontier PDF Sample
          </Button>
          <Input
            type="month"
            value={payPeriod}
            onChange={(e) => setPayPeriod(e.target.value)}
            className="w-36"
          />
          <Button
            onClick={() => runPayrollMutation.mutate()}
            disabled={runPayrollMutation.isPending}
          >
            <Play className="mr-2 h-4 w-4" />
            Prepare Monthly Payroll
          </Button>
        </div>
      </div>

      {statusBanner ? (
        <div className="flex items-center justify-between rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs text-emerald-900">
          <span>{statusBanner}</span>
          <button
            type="button"
            onClick={() => setStatusBanner(null)}
            className="text-emerald-700 hover:text-emerald-950"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      ) : null}

      {errMsg ? (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">
          {errMsg}
        </div>
      ) : null}

      <div className="grid gap-4 md:grid-cols-4">
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Active Workforce (WFH / WFO / Hybrid)</CardDescription>
            <CardTitle className="text-2xl">{dash?.employees_count ?? 0}</CardTitle>
            <p className="text-[11px] text-slate-500">
              {wfhCount} WFH &bull; {wfoCount} WFO &bull; {hybridCount} Hybrid
            </p>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Latest Gross Payroll</CardDescription>
            <CardTitle className="text-2xl">
              {latestRun
                ? formatMoney(latestRun.total_gross_salary, currency)
                : formatMoney(0, currency)}
            </CardTitle>
            <p className="text-[11px] text-slate-500">
              Period: {latestRun?.pay_period ?? payPeriod}
            </p>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Total Taxes &amp; Withholdings</CardDescription>
            <CardTitle className="text-2xl">
              {latestRun
                ? formatMoney(latestRun.total_deductions, currency)
                : formatMoney(0, currency)}
            </CardTitle>
            <p className="text-[11px] text-slate-500">401k/PF + Health/ESI + State/Fed Tax</p>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Latest Net Disbursement</CardDescription>
            <CardTitle className="text-2xl text-emerald-700">
              {latestRun
                ? formatMoney(latestRun.total_net_salary, currency)
                : formatMoney(0, currency)}
            </CardTitle>
            <p className="text-[11px] text-slate-500">Status: {latestRun?.status ?? "none"}</p>
          </CardHeader>
        </Card>
      </div>

      <div className="flex flex-wrap gap-2 border-b border-slate-200 pb-3">
        {(
          [
            ["runs", "Monthly Runs, Editable Payslips & Approvals"],
            ["employees", "Employees, Salary Components & Tax Rules"],
            ["attendance", "CSV / Excel / PDF & Time-Tracker (WFH / WFO)"],
          ] as const
        ).map(([k, label]) => (
          <Button
            key={k}
            size="sm"
            variant={tab === k ? "default" : "outline"}
            onClick={() => setTab(k)}
          >
            {label}
          </Button>
        ))}
      </div>

      {tab === "runs" ? (
        <div className="space-y-4">
          {editingSlip ? (
            <Card className="border-indigo-300 bg-indigo-50/30">
              <CardHeader className="pb-3">
                <div className="flex items-center justify-between">
                  <div>
                    <CardTitle className="text-base">
                      Edit Payslip Components &amp; Taxes — {editingSlip.employee_name} (
                      {editingSlip.employee_code})
                    </CardTitle>
                    <CardDescription>
                      Adjust any earning, retirement/PF, healthcare/ESI, or tax withholding. Totals
                      recalculate immediately on save.
                    </CardDescription>
                  </div>
                  <Button size="sm" variant="ghost" onClick={() => setEditingSlip(null)}>
                    <X className="h-4 w-4" />
                  </Button>
                </div>
              </CardHeader>
              <CardContent className="space-y-4">
                <div className="grid gap-3 md:grid-cols-5">
                  <div>
                    <Label className="text-xs">Payable Days</Label>
                    <Input
                      type="number"
                      step="0.5"
                      value={slipDraft.payable_days ?? ""}
                      onChange={(e) =>
                        setSlipDraft((p) => ({ ...p, payable_days: e.target.value }))
                      }
                      className="mt-1 bg-white"
                    />
                  </div>
                  <div>
                    <Label className="text-xs">Base / Basic Earned</Label>
                    <Input
                      type="number"
                      step="0.01"
                      value={slipDraft.basic_earned ?? ""}
                      onChange={(e) =>
                        setSlipDraft((p) => ({ ...p, basic_earned: e.target.value }))
                      }
                      className="mt-1 bg-white"
                    />
                  </div>
                  <div>
                    <Label className="text-xs">Housing / HRA</Label>
                    <Input
                      type="number"
                      step="0.01"
                      value={slipDraft.hra_earned ?? ""}
                      onChange={(e) => setSlipDraft((p) => ({ ...p, hra_earned: e.target.value }))}
                      className="mt-1 bg-white"
                    />
                  </div>
                  <div>
                    <Label className="text-xs">Special / Remote Allowance</Label>
                    <Input
                      type="number"
                      step="0.01"
                      value={slipDraft.special_allowance_earned ?? ""}
                      onChange={(e) =>
                        setSlipDraft((p) => ({ ...p, special_allowance_earned: e.target.value }))
                      }
                      className="mt-1 bg-white"
                    />
                  </div>
                  <div>
                    <Label className="text-xs">Bonus / Overtime / Other</Label>
                    <Input
                      type="number"
                      step="0.01"
                      value={slipDraft.other_allowances_earned ?? ""}
                      onChange={(e) =>
                        setSlipDraft((p) => ({ ...p, other_allowances_earned: e.target.value }))
                      }
                      className="mt-1 bg-white"
                    />
                  </div>
                  <div>
                    <Label className="text-xs">401(k) / PF Employee</Label>
                    <Input
                      type="number"
                      step="0.01"
                      value={slipDraft.pf_employee ?? ""}
                      onChange={(e) => setSlipDraft((p) => ({ ...p, pf_employee: e.target.value }))}
                      className="mt-1 bg-white"
                    />
                  </div>
                  <div>
                    <Label className="text-xs">Healthcare / ESI Emp</Label>
                    <Input
                      type="number"
                      step="0.01"
                      value={slipDraft.esi_employee ?? ""}
                      onChange={(e) =>
                        setSlipDraft((p) => ({ ...p, esi_employee: e.target.value }))
                      }
                      className="mt-1 bg-white"
                    />
                  </div>
                  <div>
                    <Label className="text-xs">State / Local / PT Tax</Label>
                    <Input
                      type="number"
                      step="0.01"
                      value={slipDraft.professional_tax ?? ""}
                      onChange={(e) =>
                        setSlipDraft((p) => ({ ...p, professional_tax: e.target.value }))
                      }
                      className="mt-1 bg-white"
                    />
                  </div>
                  <div>
                    <Label className="text-xs">Federal / Income Tax &amp; Other</Label>
                    <Input
                      type="number"
                      step="0.01"
                      value={slipDraft.other_deductions ?? ""}
                      onChange={(e) =>
                        setSlipDraft((p) => ({ ...p, other_deductions: e.target.value }))
                      }
                      className="mt-1 bg-white"
                    />
                  </div>
                  <div>
                    <Label className="text-xs">Adjustment Note</Label>
                    <Input
                      value={slipDraft.override_reason ?? ""}
                      onChange={(e) =>
                        setSlipDraft((p) => ({ ...p, override_reason: e.target.value }))
                      }
                      placeholder="e.g. Overtime / tax adjustment"
                      className="mt-1 bg-white"
                    />
                  </div>
                </div>
                <div className="flex flex-wrap items-center justify-between gap-3 border-t border-indigo-200 pt-3 text-xs">
                  <div className="flex flex-wrap gap-4 text-slate-700">
                    <span>
                      Live Gross: <strong>{formatMoney(liveDraftGross, currency)}</strong>
                    </span>
                    <span>
                      Live Deductions: <strong>{formatMoney(liveDraftDed, currency)}</strong>
                    </span>
                    <span className="text-emerald-700">
                      Live Net Pay:{" "}
                      <strong>
                        {formatMoney(Math.max(0, liveDraftGross - liveDraftDed), currency)}
                      </strong>
                    </span>
                  </div>
                  <div className="flex gap-2">
                    <Button size="sm" variant="outline" onClick={() => setEditingSlip(null)}>
                      Cancel
                    </Button>
                    <Button
                      size="sm"
                      disabled={updateSlipMutation.isPending}
                      onClick={() => updateSlipMutation.mutate()}
                    >
                      <Save className="mr-1.5 h-3.5 w-3.5" />
                      Save &amp; Recalculate
                    </Button>
                  </div>
                </div>
              </CardContent>
            </Card>
          ) : null}

          <Card className="border-indigo-200 bg-indigo-50/40">
            <CardContent className="flex flex-wrap items-center justify-between gap-3 py-3">
              <div>
                <p className="text-xs font-semibold text-indigo-950">
                  Import Real Client Payroll Packet PDF (e.g. Frontier / Moos Chiro / ND Fitness)
                </p>
                <p className="text-[11px] text-indigo-700">
                  Extracts employees, Team memberships, hours worked, Federal/FICA/State taxes &amp;
                  editable payslips directly from any Payroll Register PDF.
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <Input
                  type="file"
                  accept=".pdf"
                  onChange={(e) => setPacketPdfFile(e.target.files?.[0] ?? null)}
                  className="h-8 w-64 bg-white text-xs"
                />
                <Button
                  size="sm"
                  disabled={!packetPdfFile || uploadPacketPdfMutation.isPending}
                  onClick={() => uploadPacketPdfMutation.mutate()}
                >
                  <Upload className="mr-1.5 h-3.5 w-3.5" />
                  {uploadPacketPdfMutation.isPending
                    ? "Extracting PDF..."
                    : "Upload Payroll Packet PDF"}
                </Button>
              </div>
            </CardContent>
          </Card>

          {(dash?.runs ?? []).length === 0 ? (
            <Card>
              <CardContent className="flex flex-col items-center justify-center gap-3 py-10 text-center text-sm text-slate-600">
                <p>
                  No payroll runs generated yet. Click below to seed a US hybrid team or load the
                  Frontier Payroll PDF sample.
                </p>
                <div className="flex flex-wrap gap-2">
                  <Button size="sm" onClick={() => demoSeedMutation.mutate("us")}>
                    <Sparkles className="mr-1.5 h-4 w-4" />
                    Load US Demo Data
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => demoSeedMutation.mutate("frontier")}
                  >
                    <FileSpreadsheet className="mr-1.5 h-4 w-4 text-indigo-600" />
                    Load Frontier PDF Sample
                  </Button>
                </div>
              </CardContent>
            </Card>
          ) : null}

          {(dash?.runs ?? []).map((r) => (
            <Card key={r.id}>
              <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                <div>
                  <CardTitle className="text-lg">Pay Period {r.pay_period}</CardTitle>
                  <CardDescription>
                    Employees: {r.total_employees} &bull; 401k/PF:{" "}
                    {formatMoney(r.total_pf_employee, currency)} &bull; Health/ESI:{" "}
                    {formatMoney(r.total_esi_employee, currency)} &bull; State/PT:{" "}
                    {formatMoney(r.total_professional_tax, currency)} &bull; Total Ded:{" "}
                    {formatMoney(r.total_deductions, currency)}
                  </CardDescription>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <Badge
                    variant={
                      r.status === "approved" || r.status === "posted" ? "success" : "warning"
                    }
                  >
                    {r.status}
                  </Badge>
                  {r.status === "pending_reviewer" ? (
                    <Button size="sm" onClick={() => reviewerApproveMutation.mutate(r.id)}>
                      <ShieldCheck className="mr-2 h-4 w-4" />
                      Reviewer Approve
                    </Button>
                  ) : null}
                  {r.status === "pending_checker" ? (
                    <Button size="sm" onClick={() => checkerApproveMutation.mutate(r.id)}>
                      <CheckCircle2 className="mr-2 h-4 w-4" />
                      Checker Approve &amp; Post
                    </Button>
                  ) : null}
                  {r.status === "approved" || r.status === "posted" ? (
                    <Button size="sm" variant="outline" onClick={() => notifyMutation.mutate(r.id)}>
                      <Mail className="mr-2 h-4 w-4" />
                      Notify Payslips
                    </Button>
                  ) : null}
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => handleDownloadReport(r.id, "xlsx")}
                  >
                    <FileSpreadsheet className="mr-1 h-4 w-4" />
                    XLSX
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => handleDownloadReport(r.id, "pdf")}
                  >
                    <Download className="mr-1 h-4 w-4" />
                    PDF
                  </Button>
                </div>
              </CardHeader>
              <CardContent className="space-y-4">
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-slate-200 bg-slate-50 text-slate-600">
                      <tr>
                        <th className="px-2.5 py-2">Emp</th>
                        <th className="px-2.5 py-2">Days (LOP)</th>
                        <th className="px-2.5 py-2">Base / Housing / Bonus</th>
                        <th className="px-2.5 py-2">Gross</th>
                        <th className="px-2.5 py-2">401k/PF</th>
                        <th className="px-2.5 py-2">Health/ESI</th>
                        <th className="px-2.5 py-2">State/PT</th>
                        <th className="px-2.5 py-2">Fed/Inc Tax + Other</th>
                        <th className="px-2.5 py-2">Net Pay</th>
                        <th className="px-2.5 py-2">Actions</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {r.payslips.map((s) => (
                        <tr key={s.id}>
                          <td className="px-2.5 py-2 font-medium">
                            <div>
                              {s.employee_name} ({s.employee_code})
                            </div>
                            {Boolean(s.calculation_notes?.manual_override) ? (
                              <Badge variant="outline" className="mt-0.5 text-[10px]">
                                Edited
                              </Badge>
                            ) : null}
                          </td>
                          <td className="px-2.5 py-2 whitespace-nowrap">
                            {s.payable_days}/{s.calendar_days} ({s.unpaid_leave_days})
                          </td>
                          <td className="px-2.5 py-2 whitespace-nowrap text-slate-600">
                            {formatMoney(s.basic_earned, currency)} /{" "}
                            {formatMoney(s.hra_earned, currency)} /{" "}
                            {formatMoney(
                              Number(s.special_allowance_earned) +
                                Number(s.other_allowances_earned),
                              currency,
                            )}
                          </td>
                          <td className="px-2.5 py-2 font-medium">
                            {formatMoney(s.gross_salary, currency)}
                          </td>
                          <td className="px-2.5 py-2">{formatMoney(s.pf_employee, currency)}</td>
                          <td className="px-2.5 py-2">{formatMoney(s.esi_employee, currency)}</td>
                          <td className="px-2.5 py-2">
                            {formatMoney(s.professional_tax, currency)}
                          </td>
                          <td className="px-2.5 py-2">
                            {formatMoney(s.other_deductions, currency)}
                          </td>
                          <td className="px-2.5 py-2 font-semibold text-emerald-700">
                            {formatMoney(s.net_salary, currency)}
                          </td>
                          <td className="px-2.5 py-2">
                            <div className="flex items-center gap-1">
                              {(r.status === "draft" || r.status === "pending_reviewer") && (
                                <Button
                                  size="sm"
                                  variant="outline"
                                  onClick={() => openEditPayslip(s)}
                                >
                                  <Edit3 className="mr-1 h-3 w-3" />
                                  Edit
                                </Button>
                              )}
                              <Button
                                size="sm"
                                variant="ghost"
                                onClick={() =>
                                  handleDownloadPayslip(s.id, s.employee_code, s.pay_period)
                                }
                              >
                                PDF
                              </Button>
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                {r.salary_voucher_preview?.entries?.length ? (
                  <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs">
                    <p className="font-semibold text-slate-800">
                      Balanced Accounting Journal Preview (
                      {r.salary_voucher_preview.external_reference})
                    </p>
                    <div className="mt-2 grid gap-2 sm:grid-cols-3 md:grid-cols-5">
                      {r.salary_voucher_preview.entries.map((entry, idx) => (
                        <div
                          key={idx}
                          className="rounded border border-slate-200 bg-white px-2.5 py-1.5"
                        >
                          <div className="text-[11px] text-slate-500">
                            {entry.is_debit ? "DR" : "CR"} &bull; {entry.ledger_name}
                          </div>
                          <div className="font-semibold text-slate-900">
                            {formatMoney(entry.amount, currency)}
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                ) : null}
              </CardContent>
            </Card>
          ))}
        </div>
      ) : null}

      {tab === "employees" ? (
        <div className="space-y-4">
          {editingEmp ? (
            <Card className="border-indigo-300 bg-indigo-50/30">
              <CardHeader className="pb-3">
                <div className="flex items-center justify-between">
                  <div>
                    <CardTitle className="text-base">
                      Edit Salary Package &amp; Tax Calculation — {editingEmp.employee_code} (
                      {editingEmp.full_name})
                    </CardTitle>
                    <CardDescription>
                      Every salary component and statutory/income tax rule is live-editable and
                      creates an effective-dated salary revision audit entry.
                    </CardDescription>
                  </div>
                  <Button size="sm" variant="ghost" onClick={() => setEditingEmp(null)}>
                    <X className="h-4 w-4" />
                  </Button>
                </div>
              </CardHeader>
              <CardContent className="space-y-4">
                <div className="grid gap-3 md:grid-cols-4">
                  <div>
                    <Label className="text-xs">Full Name</Label>
                    <Input
                      value={String(empDraft.full_name ?? "")}
                      onChange={(e) => setEmpDraft((p) => ({ ...p, full_name: e.target.value }))}
                      className="mt-1 bg-white"
                    />
                  </div>
                  <div>
                    <Label className="text-xs">Department</Label>
                    <Input
                      value={String(empDraft.department ?? "")}
                      onChange={(e) => setEmpDraft((p) => ({ ...p, department: e.target.value }))}
                      className="mt-1 bg-white"
                    />
                  </div>
                  <div>
                    <Label className="text-xs">Designation</Label>
                    <Input
                      value={String(empDraft.designation ?? "")}
                      onChange={(e) => setEmpDraft((p) => ({ ...p, designation: e.target.value }))}
                      className="mt-1 bg-white"
                    />
                  </div>
                  <div>
                    <Label className="text-xs">Work Mode</Label>
                    <select
                      value={String(empDraft.work_mode ?? "hybrid")}
                      onChange={(e) => setEmpDraft((p) => ({ ...p, work_mode: e.target.value }))}
                      className="mt-1 h-9 w-full rounded-md border border-slate-200 bg-white px-2 text-sm"
                    >
                      <option value="wfh">WFH (Remote)</option>
                      <option value="wfo">WFO (In Office)</option>
                      <option value="hybrid">Hybrid</option>
                    </select>
                  </div>

                  <div>
                    <Label className="text-xs">Base / Basic Salary</Label>
                    <Input
                      type="number"
                      step="0.01"
                      value={String(empDraft.basic_salary ?? "")}
                      onChange={(e) => setEmpDraft((p) => ({ ...p, basic_salary: e.target.value }))}
                      className="mt-1 bg-white"
                    />
                  </div>
                  <div>
                    <Label className="text-xs">Housing / HRA Allowance</Label>
                    <Input
                      type="number"
                      step="0.01"
                      value={String(empDraft.hra_amount ?? "")}
                      onChange={(e) => setEmpDraft((p) => ({ ...p, hra_amount: e.target.value }))}
                      className="mt-1 bg-white"
                    />
                  </div>
                  <div>
                    <Label className="text-xs">Special / Remote Stipend</Label>
                    <Input
                      type="number"
                      step="0.01"
                      value={String(empDraft.special_allowance ?? "")}
                      onChange={(e) =>
                        setEmpDraft((p) => ({ ...p, special_allowance: e.target.value }))
                      }
                      className="mt-1 bg-white"
                    />
                  </div>
                  <div>
                    <Label className="text-xs">Other Allowances / Bonus</Label>
                    <Input
                      type="number"
                      step="0.01"
                      value={String(empDraft.other_allowances ?? "")}
                      onChange={(e) =>
                        setEmpDraft((p) => ({ ...p, other_allowances: e.target.value }))
                      }
                      className="mt-1 bg-white"
                    />
                  </div>

                  <div>
                    <Label className="text-xs">Income / Federal Tax (%)</Label>
                    <Input
                      type="number"
                      step="0.1"
                      value={String(empDraft.tax_rate_percent ?? "0")}
                      onChange={(e) =>
                        setEmpDraft((p) => ({ ...p, tax_rate_percent: e.target.value }))
                      }
                      className="mt-1 bg-white"
                    />
                  </div>
                  <div>
                    <Label className="text-xs">Fixed Pre-Tax / Benefit Ded</Label>
                    <Input
                      type="number"
                      step="0.01"
                      value={String(empDraft.other_fixed_deductions ?? "0")}
                      onChange={(e) =>
                        setEmpDraft((p) => ({ ...p, other_fixed_deductions: e.target.value }))
                      }
                      className="mt-1 bg-white"
                    />
                  </div>
                  <div>
                    <Label className="text-xs">State / Jurisdiction</Label>
                    <Input
                      value={String(empDraft.pt_state ?? "")}
                      onChange={(e) => setEmpDraft((p) => ({ ...p, pt_state: e.target.value }))}
                      className="mt-1 bg-white"
                    />
                  </div>
                  <div>
                    <Label className="text-xs">State / PT Fixed Override</Label>
                    <Input
                      type="number"
                      step="0.01"
                      placeholder="Auto slab if blank"
                      value={String(empDraft.pt_monthly_override ?? "")}
                      onChange={(e) =>
                        setEmpDraft((p) => ({ ...p, pt_monthly_override: e.target.value }))
                      }
                      className="mt-1 bg-white"
                    />
                  </div>

                  <div>
                    <Label className="text-xs">401(k) / PF Employee (%)</Label>
                    <Input
                      type="number"
                      step="0.1"
                      value={String(empDraft.pf_employee_rate_percent ?? "0")}
                      onChange={(e) =>
                        setEmpDraft((p) => ({ ...p, pf_employee_rate_percent: e.target.value }))
                      }
                      className="mt-1 bg-white"
                    />
                  </div>
                  <div>
                    <Label className="text-xs">401(k) / PF Match (%)</Label>
                    <Input
                      type="number"
                      step="0.1"
                      value={String(empDraft.pf_employer_rate_percent ?? "0")}
                      onChange={(e) =>
                        setEmpDraft((p) => ({ ...p, pf_employer_rate_percent: e.target.value }))
                      }
                      className="mt-1 bg-white"
                    />
                  </div>
                  <div>
                    <Label className="text-xs">Health / ESI Employee (%)</Label>
                    <Input
                      type="number"
                      step="0.1"
                      value={String(empDraft.esi_employee_rate_percent ?? "0")}
                      onChange={(e) =>
                        setEmpDraft((p) => ({ ...p, esi_employee_rate_percent: e.target.value }))
                      }
                      className="mt-1 bg-white"
                    />
                  </div>
                  <div>
                    <Label className="text-xs">Health / ESI Gross Ceiling</Label>
                    <Input
                      type="number"
                      step="1"
                      value={String(empDraft.esi_gross_ceiling ?? "21000")}
                      onChange={(e) =>
                        setEmpDraft((p) => ({ ...p, esi_gross_ceiling: e.target.value }))
                      }
                      className="mt-1 bg-white"
                    />
                  </div>
                </div>

                <div className="flex flex-wrap items-center justify-between gap-3 border-t border-indigo-200 pt-3">
                  <div className="flex flex-wrap gap-4 text-xs">
                    <label className="flex items-center gap-1.5">
                      <input
                        type="checkbox"
                        checked={Boolean(empDraft.pf_enabled)}
                        onChange={(e) =>
                          setEmpDraft((p) => ({ ...p, pf_enabled: e.target.checked }))
                        }
                      />
                      401(k) / PF Enabled
                    </label>
                    <label className="flex items-center gap-1.5">
                      <input
                        type="checkbox"
                        checked={Boolean(empDraft.pf_restrict_to_ceiling)}
                        onChange={(e) =>
                          setEmpDraft((p) => ({ ...p, pf_restrict_to_ceiling: e.target.checked }))
                        }
                      />
                      Cap 401(k)/PF at Wage Ceiling
                    </label>
                    <label className="flex items-center gap-1.5">
                      <input
                        type="checkbox"
                        checked={Boolean(empDraft.esi_enabled)}
                        onChange={(e) =>
                          setEmpDraft((p) => ({ ...p, esi_enabled: e.target.checked }))
                        }
                      />
                      Health / ESI Enabled
                    </label>
                    <label className="flex items-center gap-1.5">
                      <input
                        type="checkbox"
                        checked={Boolean(empDraft.pt_enabled)}
                        onChange={(e) =>
                          setEmpDraft((p) => ({ ...p, pt_enabled: e.target.checked }))
                        }
                      />
                      State Tax / PT Enabled
                    </label>
                  </div>
                  <div className="flex gap-2">
                    <Button size="sm" variant="outline" onClick={() => setEditingEmp(null)}>
                      Cancel
                    </Button>
                    <Button
                      size="sm"
                      disabled={updateEmpMutation.isPending}
                      onClick={() => updateEmpMutation.mutate()}
                    >
                      <Save className="mr-1.5 h-3.5 w-3.5" />
                      Save Components &amp; Tax Rules
                    </Button>
                  </div>
                </div>
              </CardContent>
            </Card>
          ) : null}

          <Card>
            <CardHeader>
              <CardTitle className="text-base">
                Onboard Employee, Components &amp; Tax Profile
              </CardTitle>
            </CardHeader>
            <CardContent className="grid gap-3 md:grid-cols-5">
              <div>
                <Label className="text-xs">Emp Code</Label>
                <Input value={empCode} onChange={(e) => setEmpCode(e.target.value)} />
              </div>
              <div>
                <Label className="text-xs">Full Name</Label>
                <Input value={fullName} onChange={(e) => setFullName(e.target.value)} />
              </div>
              <div>
                <Label className="text-xs">Email</Label>
                <Input value={email} onChange={(e) => setEmail(e.target.value)} />
              </div>
              <div>
                <Label className="text-xs">Department</Label>
                <Input value={department} onChange={(e) => setDepartment(e.target.value)} />
              </div>
              <div>
                <Label className="text-xs">Designation</Label>
                <Input value={designation} onChange={(e) => setDesignation(e.target.value)} />
              </div>
              <div>
                <Label className="text-xs">Work Mode</Label>
                <select
                  value={workMode}
                  onChange={(e) => setWorkMode(e.target.value as "wfh" | "wfo" | "hybrid")}
                  className="h-9 w-full rounded-md border border-slate-200 px-2 text-sm"
                >
                  <option value="wfh">WFH (Remote)</option>
                  <option value="wfo">WFO (In Office)</option>
                  <option value="hybrid">Hybrid</option>
                </select>
              </div>
              <div>
                <Label className="text-xs">Joining Date</Label>
                <Input
                  type="date"
                  value={joiningDate}
                  onChange={(e) => setJoiningDate(e.target.value)}
                />
              </div>
              <div>
                <Label className="text-xs">Base / Basic Salary</Label>
                <Input value={basicSalary} onChange={(e) => setBasicSalary(e.target.value)} />
              </div>
              <div>
                <Label className="text-xs">Housing / HRA</Label>
                <Input value={hraAmount} onChange={(e) => setHraAmount(e.target.value)} />
              </div>
              <div>
                <Label className="text-xs">Special Allowance</Label>
                <Input value={specialAllow} onChange={(e) => setSpecialAllow(e.target.value)} />
              </div>
              <div>
                <Label className="text-xs">Bonus / Other Allow</Label>
                <Input value={otherAllow} onChange={(e) => setOtherAllow(e.target.value)} />
              </div>
              <div>
                <Label className="text-xs">Income / Fed Tax (%)</Label>
                <Input value={taxRatePct} onChange={(e) => setTaxRatePct(e.target.value)} />
              </div>
              <div>
                <Label className="text-xs">401(k) / PF (%)</Label>
                <Input value={pfRatePct} onChange={(e) => setPfRatePct(e.target.value)} />
              </div>
              <div>
                <Label className="text-xs">Health / ESI (%)</Label>
                <Input value={esiRatePct} onChange={(e) => setEsiRatePct(e.target.value)} />
              </div>
              <div>
                <Label className="text-xs">Fixed Ded &bull; State</Label>
                <div className="flex gap-2">
                  <Input value={fixedDed} onChange={(e) => setFixedDed(e.target.value)} />
                  <Input
                    value={ptState}
                    onChange={(e) => setPtState(e.target.value)}
                    className="w-20"
                  />
                </div>
              </div>
              <div className="flex items-end">
                <Button onClick={() => createEmpMutation.mutate()} className="w-full">
                  <Plus className="mr-2 h-4 w-4" />
                  Add Employee
                </Button>
              </div>
              <div className="col-span-full mt-2 flex flex-wrap items-center justify-between gap-3 border-t border-slate-200 pt-3">
                <div className="flex flex-wrap items-center gap-2">
                  <Label className="text-xs font-semibold text-slate-700">
                    Bulk Upload Employees (Excel / CSV / Payroll PDF):
                  </Label>
                  <Input
                    type="file"
                    accept=".xlsx,.xlsm,.csv,.pdf"
                    onChange={(e) => setEmpFile(e.target.files?.[0] ?? null)}
                    className="h-8 w-64 text-xs"
                  />
                  <Button
                    size="sm"
                    disabled={!empFile || uploadEmpMutation.isPending}
                    onClick={() => uploadEmpMutation.mutate()}
                  >
                    <Upload className="mr-1.5 h-3.5 w-3.5" />
                    {uploadEmpMutation.isPending ? "Uploading..." : "Upload Employee Excel"}
                  </Button>
                </div>
                <div className="flex flex-wrap gap-2">
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => handleDownloadSampleEmployees("xlsx")}
                  >
                    <FileSpreadsheet className="mr-1.5 h-3.5 w-3.5 text-emerald-700" />
                    Download Sample Employee .xlsx
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => handleDownloadSampleEmployees("csv")}
                  >
                    Sample Employee CSV
                  </Button>
                </div>
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardContent className="pt-6">
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-slate-200 bg-slate-50 text-slate-600">
                    <tr>
                      <th className="px-3 py-2">Employee</th>
                      <th className="px-3 py-2">Mode</th>
                      <th className="px-3 py-2">Salary Components (Monthly)</th>
                      <th className="px-3 py-2">Editable Tax &amp; Statutory Rules</th>
                      <th className="px-3 py-2">KYC</th>
                      <th className="px-3 py-2">Actions</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {employees.map((e) => {
                      const fullPkg =
                        Number(e.basic_salary) +
                        Number(e.hra_amount) +
                        Number(e.special_allowance) +
                        Number(e.other_allowances);
                      return (
                        <tr key={e.id}>
                          <td className="px-3 py-2">
                            <div className="font-medium text-slate-900">
                              {e.employee_code} &bull; {e.full_name}
                            </div>
                            <div className="text-[11px] text-slate-500">
                              {e.designation ?? e.department ?? "-"}
                            </div>
                          </td>
                          <td className="px-3 py-2">
                            <Badge variant={e.work_mode === "wfh" ? "success" : "outline"}>
                              {e.work_mode.toUpperCase()}
                            </Badge>
                          </td>
                          <td className="px-3 py-2">
                            <div className="font-semibold">{formatMoney(fullPkg, currency)}/mo</div>
                            <div className="text-[11px] text-slate-500">
                              Base {formatMoney(e.basic_salary, currency)} + HRA{" "}
                              {formatMoney(e.hra_amount, currency)} + Spcl{" "}
                              {formatMoney(
                                Number(e.special_allowance) + Number(e.other_allowances),
                                currency,
                              )}
                            </div>
                          </td>
                          <td className="px-3 py-2 text-[11px]">
                            <div>
                              Tax: <strong>{Number(e.tax_rate_percent)}%</strong> &bull; Fixed Ded:{" "}
                              <strong>{formatMoney(e.other_fixed_deductions, currency)}</strong>
                            </div>
                            <div className="text-slate-500">
                              {e.pf_enabled
                                ? `401k/PF ${Number(e.pf_employee_rate_percent)}% `
                                : ""}
                              {e.esi_enabled
                                ? `• Health/ESI ${Number(e.esi_employee_rate_percent)}% `
                                : ""}
                              {e.pt_enabled ? `• ${e.pt_state}` : ""}
                            </div>
                          </td>
                          <td className="px-3 py-2">
                            <Badge variant={e.kyc_status === "verified" ? "success" : "outline"}>
                              {e.kyc_status}
                            </Badge>
                          </td>
                          <td className="px-3 py-2">
                            <div className="flex flex-wrap gap-1.5">
                              <Button
                                size="sm"
                                variant="outline"
                                onClick={() => openEditEmployee(e)}
                              >
                                <Edit3 className="mr-1 h-3 w-3" />
                                Edit Salary &amp; Taxes
                              </Button>
                              <Button
                                size="sm"
                                variant="ghost"
                                onClick={() => initiateKycMutation.mutate(e.id)}
                              >
                                <UserCheck className="mr-1 h-3 w-3" />
                                KYC
                              </Button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </CardContent>
          </Card>
        </div>
      ) : null}

      {tab === "attendance" ? (
        <div className="space-y-4">
          <div className="grid gap-4 lg:grid-cols-3">
            <Card>
              <CardHeader>
                <CardTitle className="text-base">Import CSV, Excel, or PDF Timesheet</CardTitle>
                <CardDescription>
                  Supports CSV, XLSX, and extractable or scanned PDFs with WFH/WFO work modes
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-3">
                <Input
                  type="file"
                  accept=".csv,.xlsx,.xlsm,.pdf"
                  onChange={(e) => setAttFile(e.target.files?.[0] ?? null)}
                />
                <div className="flex flex-wrap gap-2">
                  <Button
                    size="sm"
                    disabled={!attFile || uploadAttMutation.isPending}
                    onClick={() => uploadAttMutation.mutate()}
                  >
                    <Upload className="mr-1.5 h-3.5 w-3.5" />
                    {uploadAttMutation.isPending ? "Importing..." : "Upload Sheet / PDF"}
                  </Button>
                  <Button size="sm" variant="outline" onClick={() => handleDownloadSample("xlsx")}>
                    Sample Excel (.xlsx)
                  </Button>
                  <Button size="sm" variant="outline" onClick={() => handleDownloadSample("csv")}>
                    Sample CSV
                  </Button>
                  <Button size="sm" variant="outline" onClick={() => handleDownloadSample("pdf")}>
                    Sample PDF
                  </Button>
                </div>
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2 text-base">
                  <Clock className="h-4 w-4 text-indigo-600" />
                  Time-Tracking Software Sync (WFH / WFO)
                </CardTitle>
                <CardDescription>
                  Connect Clockify, Toggl, Hubstaff, or Webhook feeds for remote &amp; office logs
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-2.5 text-xs">
                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <Label className="text-xs">Provider</Label>
                    <select
                      value={trackerProvider}
                      onChange={(e) => setTrackerProvider(e.target.value)}
                      className="mt-1 h-8 w-full rounded-md border border-slate-200 px-2 text-xs"
                    >
                      <option value="clockify">Clockify</option>
                      <option value="toggl">Toggl Track</option>
                      <option value="hubstaff">Hubstaff</option>
                      <option value="custom_webhook">Custom REST / Webhook</option>
                    </select>
                  </div>
                  <div>
                    <Label className="text-xs">Workspace ID</Label>
                    <Input
                      value={trackerWorkspaceId}
                      onChange={(e) => setTrackerWorkspaceId(e.target.value)}
                      className="mt-1 h-8 text-xs"
                    />
                  </div>
                </div>
                <Input
                  value={trackerApiUrl}
                  onChange={(e) => setTrackerApiUrl(e.target.value)}
                  placeholder="Optional REST endpoint URL (blank = live preview sync)"
                  className="h-8 text-xs"
                />
                <Input
                  type="password"
                  value={trackerApiKey}
                  onChange={(e) => setTrackerApiKey(e.target.value)}
                  placeholder={
                    dash?.time_tracker_config?.has_api_key
                      ? "API Key saved (leave blank to keep)"
                      : "Optional API Key / Token"
                  }
                  className="h-8 text-xs"
                />
                <div className="flex flex-wrap gap-2 pt-1">
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={saveTrackerMutation.isPending}
                    onClick={() => saveTrackerMutation.mutate()}
                  >
                    Save Integration
                  </Button>
                  <Button
                    size="sm"
                    disabled={syncTrackerMutation.isPending}
                    onClick={() => syncTrackerMutation.mutate()}
                  >
                    <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
                    {syncTrackerMutation.isPending ? "Syncing..." : "Sync WFH/WFO Now"}
                  </Button>
                </div>
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle className="text-base">
                  Manual HR Attendance &amp; Mode Override
                </CardTitle>
                <CardDescription>Correct daily status, hours, or WFH vs WFO mode</CardDescription>
              </CardHeader>
              <CardContent className="space-y-2.5">
                <select
                  className="h-8 w-full rounded-md border border-slate-200 px-2 text-xs"
                  value={corrEmpId || employees[0]?.id || ""}
                  onChange={(e) => setCorrEmpId(e.target.value)}
                >
                  {employees.map((e) => (
                    <option key={e.id} value={e.id}>
                      {e.employee_code} - {e.full_name}
                    </option>
                  ))}
                </select>
                <div className="grid grid-cols-2 gap-2">
                  <Input
                    type="date"
                    value={corrDate}
                    onChange={(e) => setCorrDate(e.target.value)}
                    className="h-8 text-xs"
                  />
                  <Input
                    type="number"
                    step="0.5"
                    value={corrHours}
                    onChange={(e) => setCorrHours(e.target.value)}
                    placeholder="Hours"
                    className="h-8 text-xs"
                  />
                </div>
                <div className="flex gap-2">
                  <select
                    className="h-8 flex-1 rounded-md border border-slate-200 px-2 text-xs"
                    value={corrWorkMode}
                    onChange={(e) => setCorrWorkMode(e.target.value as "wfh" | "wfo" | "hybrid")}
                  >
                    <option value="wfh">WFH (Remote)</option>
                    <option value="wfo">WFO (Office)</option>
                    <option value="hybrid">Hybrid</option>
                  </select>
                  <select
                    className="h-8 flex-1 rounded-md border border-slate-200 px-2 text-xs"
                    value={corrStatus}
                    onChange={(e) => setCorrStatus(e.target.value)}
                  >
                    <option value="present">present</option>
                    <option value="half_day">half_day</option>
                    <option value="paid_leave">paid_leave</option>
                    <option value="unpaid_leave">unpaid_leave</option>
                    <option value="absent">absent</option>
                  </select>
                  <Button size="sm" onClick={() => correctAttMutation.mutate()}>
                    Apply
                  </Button>
                </div>
              </CardContent>
            </Card>
          </div>

          <div className="grid gap-4 lg:grid-cols-3">
            <Card className="lg:col-span-2">
              <CardHeader>
                <CardTitle className="flex items-center gap-2 text-base">
                  <Laptop className="h-4 w-4 text-emerald-600" />
                  WFH / WFO Attendance &amp; Time-Tracker Feed (
                  {dash?.attendance_records.length ?? 0})
                </CardTitle>
              </CardHeader>
              <CardContent>
                <div className="max-h-72 overflow-y-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-slate-200 bg-slate-50 text-slate-600">
                      <tr>
                        <th className="px-2.5 py-2">Date</th>
                        <th className="px-2.5 py-2">Employee</th>
                        <th className="px-2.5 py-2">Mode</th>
                        <th className="px-2.5 py-2">Hours</th>
                        <th className="px-2.5 py-2">Status</th>
                        <th className="px-2.5 py-2">Source</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {(dash?.attendance_records ?? []).map((att) => (
                        <tr key={att.id}>
                          <td className="px-2.5 py-1.5 whitespace-nowrap">{att.attendance_date}</td>
                          <td className="px-2.5 py-1.5 font-medium">
                            {att.employee_code ?? att.employee_id.slice(0, 6)}{" "}
                            {att.employee_name ? `• ${att.employee_name}` : ""}
                          </td>
                          <td className="px-2.5 py-1.5">
                            <Badge variant={att.work_mode === "wfh" ? "success" : "outline"}>
                              {att.work_mode.toUpperCase()}
                            </Badge>
                          </td>
                          <td className="px-2.5 py-1.5">{Number(att.hours_worked).toFixed(1)}h</td>
                          <td className="px-2.5 py-1.5">{att.status}</td>
                          <td className="px-2.5 py-1.5 text-slate-500">{att.source}</td>
                        </tr>
                      ))}
                      {(dash?.attendance_records ?? []).length === 0 ? (
                        <tr>
                          <td colSpan={6} className="py-6 text-center text-slate-500">
                            No attendance records yet. Upload CSV/XLSX/PDF, Sync Time Tracker, or
                            Load US Demo Data.
                          </td>
                        </tr>
                      ) : null}
                    </tbody>
                  </table>
                </div>
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle className="text-base">
                  Leave Requests ({dash?.leave_requests.length ?? 0})
                </CardTitle>
              </CardHeader>
              <CardContent className="max-h-72 space-y-2 overflow-y-auto text-xs">
                {(dash?.leave_requests ?? []).map((lv) => {
                  const emp = employees.find((e) => e.id === lv.employee_id);
                  return (
                    <div key={lv.id} className="rounded border border-slate-200 p-2.5">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-semibold">
                          {emp ? `${emp.employee_code} • ${emp.full_name}` : lv.employee_id}
                        </span>
                        <Badge variant={lv.status === "approved" ? "success" : "warning"}>
                          {lv.status}
                        </Badge>
                      </div>
                      <p className="mt-1 text-slate-600">
                        {lv.start_date} → {lv.end_date} ({lv.days_count}d &bull; {lv.leave_type})
                      </p>
                      {lv.reason ? <p className="text-slate-500">{lv.reason}</p> : null}
                      {lv.status === "pending" ? (
                        <div className="mt-2 flex gap-1.5">
                          <Button
                            size="sm"
                            onClick={() =>
                              decideLeaveMutation.mutate({ leaveId: lv.id, approve: true })
                            }
                          >
                            Approve
                          </Button>
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() =>
                              decideLeaveMutation.mutate({ leaveId: lv.id, approve: false })
                            }
                          >
                            Reject
                          </Button>
                        </div>
                      ) : null}
                    </div>
                  );
                })}
              </CardContent>
            </Card>
          </div>
        </div>
      ) : null}
    </div>
  );
}
