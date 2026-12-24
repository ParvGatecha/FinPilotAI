"""payroll_automation

Revision ID: 013_payroll_automation
Revises: 012_gst_reconciliation
Create Date: 2026-11-25 17:10:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "013_payroll_automation"
down_revision: str | Sequence[str] | None = "012_gst_reconciliation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PAYROLL_TABLES = (
    "payroll_employees",
    "payroll_salary_revisions",
    "payroll_attendance_records",
    "payroll_leave_requests",
    "payroll_runs",
    "payroll_payslips",
)


def upgrade() -> None:
    bind = op.get_bind()

    op.create_table(
        "payroll_employees",
        sa.Column("company_id", sa.Uuid(), nullable=True),
        sa.Column("user_profile_id", sa.Uuid(), nullable=True),
        sa.Column("employee_code", sa.String(length=64), nullable=False),
        sa.Column("full_name", sa.String(length=200), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=True),
        sa.Column("phone", sa.String(length=32), nullable=True),
        sa.Column("department", sa.String(length=120), nullable=True),
        sa.Column("designation", sa.String(length=120), nullable=True),
        sa.Column("joining_date", sa.Date(), nullable=False),
        sa.Column("exit_date", sa.Date(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("bank_name", sa.String(length=150), nullable=True),
        sa.Column("bank_account_number", sa.String(length=64), nullable=True),
        sa.Column("bank_ifsc", sa.String(length=16), nullable=True),
        sa.Column("bank_account_holder", sa.String(length=200), nullable=True),
        sa.Column("pf_enabled", sa.Boolean(), nullable=False),
        sa.Column("pf_uan", sa.String(length=32), nullable=True),
        sa.Column("pf_employee_rate_percent", sa.Numeric(precision=6, scale=3), nullable=False),
        sa.Column("pf_employer_rate_percent", sa.Numeric(precision=6, scale=3), nullable=False),
        sa.Column("pf_wage_ceiling", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("pf_restrict_to_ceiling", sa.Boolean(), nullable=False),
        sa.Column("esi_enabled", sa.Boolean(), nullable=False),
        sa.Column("esi_ip_number", sa.String(length=32), nullable=True),
        sa.Column("esi_employee_rate_percent", sa.Numeric(precision=6, scale=3), nullable=False),
        sa.Column("esi_employer_rate_percent", sa.Numeric(precision=6, scale=3), nullable=False),
        sa.Column("esi_gross_ceiling", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("pt_enabled", sa.Boolean(), nullable=False),
        sa.Column("pt_state", sa.String(length=64), nullable=False),
        sa.Column("pt_monthly_override", sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column("annual_paid_leave_quota", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("paid_leave_balance", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("basic_salary", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("hra_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("special_allowance", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("other_allowances", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("other_fixed_deductions", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column(
            "kyc_status",
            sa.Enum(
                "not_initiated",
                "consent_pending",
                "verified",
                "failed",
                name="kyc_verification_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("kyc_provider", sa.String(length=64), nullable=True),
        sa.Column("kyc_reference_id", sa.String(length=128), nullable=True),
        sa.Column("kyc_verified_name", sa.String(length=200), nullable=True),
        sa.Column("kyc_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["user_profile_id"], ["user_profiles.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "employee_code", name="uq_payroll_emp_org_code"),
    )
    for col in ("company_id", "employee_code", "is_active", "joining_date", "organization_id", "user_profile_id"):
        op.create_index(f"ix_payroll_employees_{col}", "payroll_employees", [col])

    op.create_table(
        "payroll_salary_revisions",
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("basic_salary", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("hra_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("special_allowance", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("other_allowances", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("other_fixed_deductions", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("reason", sa.String(length=255), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["user_profiles.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["employee_id"], ["payroll_employees.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    for col in ("effective_from", "employee_id", "organization_id"):
        op.create_index(f"ix_payroll_salary_revisions_{col}", "payroll_salary_revisions", [col])

    op.create_table(
        "payroll_attendance_records",
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("attendance_date", sa.Date(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "present",
                "absent",
                "half_day",
                "paid_leave",
                "unpaid_leave",
                "holiday",
                "weekly_off",
                name="attendance_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("hours_worked", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("is_manual_correction", sa.Boolean(), nullable=False),
        sa.Column("corrected_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("remarks", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["corrected_by_user_id"], ["user_profiles.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["employee_id"], ["payroll_employees.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id",
            "employee_id",
            "attendance_date",
            name="uq_payroll_att_org_emp_date",
        ),
    )
    for col in ("attendance_date", "employee_id", "organization_id", "status"):
        op.create_index(f"ix_payroll_attendance_records_{col}", "payroll_attendance_records", [col])

    op.create_table(
        "payroll_leave_requests",
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("leave_type", sa.String(length=32), nullable=False),
        sa.Column("days_count", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "approved",
                "rejected",
                name="leave_request_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("decided_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["decided_by_user_id"], ["user_profiles.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["employee_id"], ["payroll_employees.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    for col in ("employee_id", "organization_id", "status"):
        op.create_index(f"ix_payroll_leave_requests_{col}", "payroll_leave_requests", [col])

    op.create_table(
        "payroll_runs",
        sa.Column("company_id", sa.Uuid(), nullable=True),
        sa.Column("tally_connection_id", sa.Uuid(), nullable=True),
        sa.Column("tally_voucher_id", sa.Uuid(), nullable=True),
        sa.Column("workflow_instance_id", sa.Uuid(), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("pay_period", sa.String(length=7), nullable=False),
        sa.Column("run_date", sa.Date(), nullable=False),
        sa.Column("total_employees", sa.Integer(), nullable=False),
        sa.Column("total_gross_salary", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("total_pf_employee", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("total_pf_employer", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("total_esi_employee", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("total_esi_employer", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("total_professional_tax", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("total_deductions", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("total_net_salary", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("salary_voucher_preview", sa.JSON(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "draft",
                "pending_reviewer",
                "pending_checker",
                "approved",
                "posted",
                "rejected",
                "failed",
                name="payroll_run_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("posting_result", sa.JSON(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["user_profiles.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["tally_connection_id"], ["tally_connections.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["tally_voucher_id"], ["tally_vouchers.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["workflow_instance_id"], ["workflow_instances.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    for col in (
        "company_id",
        "organization_id",
        "pay_period",
        "status",
        "tally_connection_id",
        "tally_voucher_id",
        "workflow_instance_id",
    ):
        op.create_index(f"ix_payroll_runs_{col}", "payroll_runs", [col])

    op.create_table(
        "payroll_payslips",
        sa.Column("payroll_run_id", sa.Uuid(), nullable=False),
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("pay_period", sa.String(length=7), nullable=False),
        sa.Column("employee_code", sa.String(length=64), nullable=False),
        sa.Column("employee_name", sa.String(length=200), nullable=False),
        sa.Column("calendar_days", sa.Integer(), nullable=False),
        sa.Column("working_days", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("paid_leave_days", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("unpaid_leave_days", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("payable_days", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("basic_earned", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("hra_earned", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("special_allowance_earned", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("other_allowances_earned", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("gross_salary", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("leave_deduction_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("pf_employee", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("pf_employer", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("esi_employee", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("esi_employer", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("professional_tax", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("other_deductions", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("total_deductions", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("net_salary", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("calculation_notes", sa.JSON(), nullable=False),
        sa.Column("notification_sent", sa.Boolean(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["employee_id"], ["payroll_employees.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["payroll_run_id"], ["payroll_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("payroll_run_id", "employee_id", name="uq_payroll_payslip_run_emp"),
    )
    for col in ("employee_id", "organization_id", "pay_period", "payroll_run_id"):
        op.create_index(f"ix_payroll_payslips_{col}", "payroll_payslips", [col])

    if bind.dialect.name == "postgresql":
        for tbl in PAYROLL_TABLES:
            op.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY;")
            op.execute(f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY;")
            op.execute(
                f"""
                CREATE POLICY {tbl}_tenant_isolation ON {tbl}
                USING (
                    current_setting('app.current_organization_id', true) IS NOT NULL
                    AND current_setting('app.current_organization_id', true) <> ''
                    AND organization_id = current_setting('app.current_organization_id', true)::uuid
                );
                """
            )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for tbl in PAYROLL_TABLES:
            op.execute(f"DROP POLICY IF EXISTS {tbl}_tenant_isolation ON {tbl};")
            op.execute(f"ALTER TABLE {tbl} NO FORCE ROW LEVEL SECURITY;")
            op.execute(f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY;")

    op.drop_table("payroll_payslips")
    op.drop_table("payroll_runs")
    op.drop_table("payroll_leave_requests")
    op.drop_table("payroll_attendance_records")
    op.drop_table("payroll_salary_revisions")
    op.drop_table("payroll_employees")
