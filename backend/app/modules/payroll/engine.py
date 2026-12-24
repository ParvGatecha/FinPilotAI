"""Deterministic monthly payroll engine: attendance, leaves, pro-ration, PF, ESI, PT."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from app.core.financial import round_money
from app.modules.payroll.models import (
    AttendanceStatus,
    PayrollAttendanceRecord,
    PayrollEmployee,
    PayrollSalaryRevision,
)


@dataclass(frozen=True)
class EffectiveSalaryStructure:
    basic_salary: Decimal
    hra_amount: Decimal
    special_allowance: Decimal
    other_allowances: Decimal
    other_fixed_deductions: Decimal
    revision_effective_from: date


@dataclass(frozen=True)
class EmployeePayrollCalculation:
    calendar_days: int
    working_days: Decimal
    paid_leave_days: Decimal
    unpaid_leave_days: Decimal
    payable_days: Decimal
    basic_earned: Decimal
    hra_earned: Decimal
    special_allowance_earned: Decimal
    other_allowances_earned: Decimal
    gross_salary: Decimal
    leave_deduction_amount: Decimal
    pf_employee: Decimal
    pf_employer: Decimal
    esi_employee: Decimal
    esi_employer: Decimal
    professional_tax: Decimal
    other_deductions: Decimal
    total_deductions: Decimal
    net_salary: Decimal
    calculation_notes: dict[str, Any]


def resolve_salary_structure(
    *,
    employee: PayrollEmployee,
    revisions: list[PayrollSalaryRevision],
    period_end: date,
) -> EffectiveSalaryStructure:
    """Resolve active effective-dated salary structure valid at `period_end`."""
    applicable = [r for r in revisions if r.effective_from <= period_end]
    if applicable:
        latest = max(applicable, key=lambda r: (r.effective_from.toordinal(), r.created_at))
        return EffectiveSalaryStructure(
            basic_salary=Decimal(latest.basic_salary),
            hra_amount=Decimal(latest.hra_amount),
            special_allowance=Decimal(latest.special_allowance),
            other_allowances=Decimal(latest.other_allowances),
            other_fixed_deductions=Decimal(latest.other_fixed_deductions),
            revision_effective_from=latest.effective_from,
        )
    return EffectiveSalaryStructure(
        basic_salary=Decimal(employee.basic_salary),
        hra_amount=Decimal(employee.hra_amount),
        special_allowance=Decimal(employee.special_allowance),
        other_allowances=Decimal(employee.other_allowances),
        other_fixed_deductions=Decimal(employee.other_fixed_deductions),
        revision_effective_from=employee.joining_date,
    )


def calculate_professional_tax(
    *,
    pt_state: str,
    gross_salary: Decimal,
    pay_month: int,
    override_amount: Decimal | None,
) -> Decimal:
    """Compute monthly Professional Tax from statutory state slabs or employee override."""
    if gross_salary <= Decimal("0"):
        return Decimal("0.0000")
    if override_amount is not None:
        return round_money(override_amount)

    st = pt_state.strip().lower()
    if "karnataka" in st:
        return Decimal("200.0000") if gross_salary >= Decimal("25000") else Decimal("0.0000")
    if "gujarat" in st:
        return Decimal("200.0000") if gross_salary >= Decimal("12000") else Decimal("0.0000")

    # Standard Maharashtra / general slab
    if gross_salary > Decimal("10000"):
        return (
            Decimal("300.0000") if pay_month == 2 and "maharashtra" in st else Decimal("200.0000")
        )
    if gross_salary > Decimal("7500"):
        return Decimal("175.0000")
    return Decimal("0.0000")


def calculate_employee_payroll_line(
    *,
    employee: PayrollEmployee,
    salary: EffectiveSalaryStructure,
    attendance_rows: list[PayrollAttendanceRecord],
    year: int,
    month: int,
) -> EmployeePayrollCalculation | None:
    """Compute deterministic monthly salary, pro-rata tenure, leave LOP, PF, ESI, PT, and Net."""
    days_in_month = calendar.monthrange(year, month)[1]
    period_start = date(year, month, 1)
    period_end = date(year, month, days_in_month)

    if employee.joining_date > period_end:
        return None
    if employee.exit_date is not None and employee.exit_date < period_start:
        return None

    active_start = max(period_start, employee.joining_date)
    active_end = min(period_end, employee.exit_date) if employee.exit_date else period_end
    active_calendar_days = Decimal((active_end - active_start).days + 1)

    paid_leave = Decimal("0.00")
    unpaid_leave = Decimal("0.00")
    explicit_present_or_off = Decimal("0.00")

    for att in attendance_rows:
        if not (active_start <= att.attendance_date <= active_end):
            continue
        if att.status == AttendanceStatus.PAID_LEAVE:
            paid_leave += Decimal("1.00")
        elif att.status in (AttendanceStatus.UNPAID_LEAVE, AttendanceStatus.ABSENT):
            unpaid_leave += Decimal("1.00")
        elif att.status == AttendanceStatus.HALF_DAY:
            explicit_present_or_off += Decimal("0.50")
            unpaid_leave += Decimal("0.50")
        else:
            explicit_present_or_off += Decimal("1.00")

    payable_days = max(Decimal("0.00"), active_calendar_days - unpaid_leave)
    working_days = (
        explicit_present_or_off
        if attendance_rows
        else max(Decimal("0.00"), active_calendar_days - paid_leave - unpaid_leave)
    )

    proration = payable_days / Decimal(days_in_month)

    full_monthly_gross = round_money(
        salary.basic_salary + salary.hra_amount + salary.special_allowance + salary.other_allowances
    )
    basic_earned = round_money(salary.basic_salary * proration)
    hra_earned = round_money(salary.hra_amount * proration)
    special_earned = round_money(salary.special_allowance * proration)
    other_earned = round_money(salary.other_allowances * proration)
    gross_salary = round_money(basic_earned + hra_earned + special_earned + other_earned)
    leave_deduction = round_money(max(Decimal("0.0000"), full_monthly_gross - gross_salary))

    # PF Calculation (Employee + Employer)
    if employee.pf_enabled and gross_salary > Decimal("0"):
        pf_base = (
            min(basic_earned, Decimal(employee.pf_wage_ceiling))
            if employee.pf_restrict_to_ceiling
            else basic_earned
        )
        pf_emp = round_money(pf_base * Decimal(employee.pf_employee_rate_percent) / Decimal("100"))
        pf_er = round_money(pf_base * Decimal(employee.pf_employer_rate_percent) / Decimal("100"))
    else:
        pf_base = Decimal("0.0000")
        pf_emp = Decimal("0.0000")
        pf_er = Decimal("0.0000")

    # ESI Applicability (only when full_monthly_gross <= esi_gross_ceiling)
    esi_eligible = bool(
        employee.esi_enabled
        and gross_salary > Decimal("0")
        and full_monthly_gross <= Decimal(employee.esi_gross_ceiling)
    )
    if esi_eligible:
        esi_emp = round_money(
            gross_salary * Decimal(employee.esi_employee_rate_percent) / Decimal("100")
        )
        esi_er = round_money(
            gross_salary * Decimal(employee.esi_employer_rate_percent) / Decimal("100")
        )
    else:
        esi_emp = Decimal("0.0000")
        esi_er = Decimal("0.0000")

    pt = (
        calculate_professional_tax(
            pt_state=employee.pt_state,
            gross_salary=gross_salary,
            pay_month=month,
            override_amount=Decimal(employee.pt_monthly_override)
            if employee.pt_monthly_override is not None
            else None,
        )
        if employee.pt_enabled
        else Decimal("0.0000")
    )

    other_fixed = (
        round_money(salary.other_fixed_deductions)
        if gross_salary > Decimal("0")
        else Decimal("0.0000")
    )
    tax_rate = Decimal(getattr(employee, "tax_rate_percent", Decimal("0.000")) or Decimal("0.000"))
    income_tax = (
        round_money(gross_salary * tax_rate / Decimal("100"))
        if gross_salary > Decimal("0") and tax_rate > Decimal("0")
        else Decimal("0.0000")
    )
    other_ded = round_money(other_fixed + income_tax)
    total_ded = round_money(pf_emp + esi_emp + pt + other_ded)
    net_sal = round_money(max(Decimal("0.0000"), gross_salary - total_ded))

    return EmployeePayrollCalculation(
        calendar_days=days_in_month,
        working_days=working_days,
        paid_leave_days=paid_leave,
        unpaid_leave_days=unpaid_leave,
        payable_days=payable_days,
        basic_earned=basic_earned,
        hra_earned=hra_earned,
        special_allowance_earned=special_earned,
        other_allowances_earned=other_earned,
        gross_salary=gross_salary,
        leave_deduction_amount=leave_deduction,
        pf_employee=pf_emp,
        pf_employer=pf_er,
        esi_employee=esi_emp,
        esi_employer=esi_er,
        professional_tax=pt,
        other_deductions=other_ded,
        total_deductions=total_ded,
        net_salary=net_sal,
        calculation_notes={
            "revision_effective_from": salary.revision_effective_from.isoformat(),
            "full_monthly_gross": str(full_monthly_gross),
            "active_calendar_days": str(active_calendar_days),
            "pf_wage_base": str(pf_base),
            "esi_applicable": esi_eligible,
            "pt_state": employee.pt_state,
            "tax_rate_percent": str(tax_rate),
            "income_tax": str(income_tax),
            "other_fixed_deductions": str(other_fixed),
            "work_mode": getattr(employee, "work_mode", "hybrid"),
        },
    )
