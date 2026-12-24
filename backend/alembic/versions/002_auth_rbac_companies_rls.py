"""auth_rbac_companies_rls

Revision ID: 002_auth_rbac_rls
Revises: 9479bae43517
Create Date: 2026-11-25 11:20:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "002_auth_rbac_rls"
down_revision: str | Sequence[str] | None = "9479bae43517"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_SCOPED_TABLES = (
    "companies",
    "company_settings",
    "role_permissions",
    "invitations",
    "approval_requests",
    "audit_logs",
    "idempotency_records",
)


def upgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"

    # 1. Rename users -> user_profiles and extend profile attributes
    op.rename_table("users", "user_profiles")
    with op.batch_alter_table("user_profiles") as batch_op:
        batch_op.add_column(sa.Column("phone", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("job_title", sa.String(length=120), nullable=True))
        batch_op.add_column(sa.Column("avatar_url", sa.String(length=500), nullable=True))
        batch_op.add_column(
            sa.Column(
                "email_verified",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )
        batch_op.add_column(
            sa.Column(
                "is_super_admin",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )
        batch_op.add_column(
            sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True)
        )

    # 2. Extend organizations
    with op.batch_alter_table("organizations") as batch_op:
        batch_op.add_column(sa.Column("legal_name", sa.String(length=250), nullable=True))
        batch_op.add_column(
            sa.Column("country", sa.String(length=2), nullable=False, server_default="IN")
        )
        batch_op.add_column(
            sa.Column(
                "timezone",
                sa.String(length=64),
                nullable=False,
                server_default="Asia/Kolkata",
            )
        )
        batch_op.add_column(
            sa.Column(
                "fiscal_year_start_month",
                sa.Integer(),
                nullable=False,
                server_default="4",
            )
        )
        batch_op.add_column(
            sa.Column("created_by_user_id", sa.Uuid(), nullable=True)
        )
        batch_op.create_index(
            "ix_organizations_created_by_user_id",
            ["created_by_user_id"],
            unique=False,
        )
        batch_op.create_foreign_key(
            "fk_organizations_created_by_user_id",
            "user_profiles",
            ["created_by_user_id"],
            ["id"],
            ondelete="SET NULL",
        )

    # 3. Rename organization_memberships -> organization_members and update role enum
    op.rename_table("organization_memberships", "organization_members")
    with op.batch_alter_table("organization_members") as batch_op:
        batch_op.alter_column(
            "role",
            existing_type=sa.String(length=20),
            type_=sa.Enum(
                "SUPER_ADMIN",
                "ORGANIZATION_OWNER",
                "ADMINISTRATOR",
                "ACCOUNTANT",
                "REVIEWER",
                "CHECKER",
                "EMPLOYEE",
                "READ_ONLY",
                name="organization_role",
                native_enum=False,
            ),
            existing_nullable=False,
        )
        batch_op.add_column(
            sa.Column("invited_by_user_id", sa.Uuid(), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "joined_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            )
        )
        batch_op.create_foreign_key(
            "fk_organization_members_invited_by",
            "user_profiles",
            ["invited_by_user_id"],
            ["id"],
            ondelete="SET NULL",
        )

    # 4. Create companies
    op.create_table(
        "companies",
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("legal_name", sa.String(length=250), nullable=False),
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("tax_id", sa.String(length=64), nullable=True),
        sa.Column("pan", sa.String(length=32), nullable=True),
        sa.Column("registration_number", sa.String(length=64), nullable=True),
        sa.Column("base_currency", sa.String(length=3), nullable=False),
        sa.Column("country", sa.String(length=2), nullable=False),
        sa.Column("address_line1", sa.String(length=255), nullable=True),
        sa.Column("city", sa.String(length=120), nullable=True),
        sa.Column("state", sa.String(length=120), nullable=True),
        sa.Column("postal_code", sa.String(length=32), nullable=True),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "code", name="uq_company_org_code"),
    )
    op.create_index("ix_companies_organization_id", "companies", ["organization_id"], unique=False)

    # 5. Create company_settings
    op.create_table(
        "company_settings",
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("fiscal_year_start_month", sa.Integer(), nullable=False),
        sa.Column("accounting_method", sa.String(length=24), nullable=False),
        sa.Column("invoice_prefix", sa.String(length=24), nullable=False),
        sa.Column("next_invoice_number", sa.Integer(), nullable=False),
        sa.Column("gst_enabled", sa.Boolean(), nullable=False),
        sa.Column("tds_enabled", sa.Boolean(), nullable=False),
        sa.Column("require_maker_checker", sa.Boolean(), nullable=False),
        sa.Column("default_payment_terms_days", sa.Integer(), nullable=False),
        sa.Column("extra_settings", sa.JSON(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("company_id"),
    )
    op.create_index(
        "ix_company_settings_company_id", "company_settings", ["company_id"], unique=True
    )
    op.create_index(
        "ix_company_settings_organization_id",
        "company_settings",
        ["organization_id"],
        unique=False,
    )

    # 6. Create role_permissions
    op.create_table(
        "role_permissions",
        sa.Column(
            "role",
            sa.Enum(
                "SUPER_ADMIN",
                "ORGANIZATION_OWNER",
                "ADMINISTRATOR",
                "ACCOUNTANT",
                "REVIEWER",
                "CHECKER",
                "EMPLOYEE",
                "READ_ONLY",
                name="organization_role",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column(
            "permission",
            sa.Enum(
                "INVOICES_VIEW",
                "INVOICES_CREATE",
                "INVOICES_EDIT",
                "INVOICES_APPROVE",
                "VOUCHERS_POST",
                "REPORTS_VIEW",
                "INTEGRATIONS_MANAGE",
                "USERS_MANAGE",
                "ORGANIZATION_SETTINGS_MANAGE",
                name="rbac_permission",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("granted", sa.Boolean(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id", "role", "permission", name="uq_role_perm_org_role_perm"
        ),
    )
    op.create_index(
        "ix_role_permissions_organization_id", "role_permissions", ["organization_id"], unique=False
    )
    op.create_index("ix_role_permissions_role", "role_permissions", ["role"], unique=False)
    op.create_index(
        "ix_role_permissions_permission", "role_permissions", ["permission"], unique=False
    )

    # 7. Create invitations
    op.create_table(
        "invitations",
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column(
            "role",
            sa.Enum(
                "SUPER_ADMIN",
                "ORGANIZATION_OWNER",
                "ADMINISTRATOR",
                "ACCOUNTANT",
                "REVIEWER",
                "CHECKER",
                "EMPLOYEE",
                "READ_ONLY",
                name="organization_role",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "PENDING",
                "ACCEPTED",
                "REVOKED",
                "EXPIRED",
                name="invitation_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("invited_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("accepted_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["accepted_by_user_id"], ["user_profiles.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["invited_by_user_id"], ["user_profiles.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_invitations_email", "invitations", ["email"], unique=False)
    op.create_index(
        "ix_invitations_organization_id", "invitations", ["organization_id"], unique=False
    )
    op.create_index("ix_invitations_status", "invitations", ["status"], unique=False)
    op.create_index("ix_invitations_token_hash", "invitations", ["token_hash"], unique=True)

    # 8. Enable PostgreSQL Row Level Security policies
    if is_postgres:
        op.execute(
            """
            CREATE OR REPLACE FUNCTION app_current_organization_id() RETURNS uuid AS $$
                SELECT NULLIF(current_setting('app.current_organization_id', true), '')::uuid;
            $$ LANGUAGE SQL STABLE;
            """
        )
        op.execute(
            """
            CREATE OR REPLACE FUNCTION app_current_user_id() RETURNS uuid AS $$
                SELECT NULLIF(current_setting('app.current_user_id', true), '')::uuid;
            $$ LANGUAGE SQL STABLE;
            """
        )

        # organization_members: readable/writable for active org context OR own user membership lookup
        op.execute("ALTER TABLE organization_members ENABLE ROW LEVEL SECURITY;")
        op.execute("ALTER TABLE organization_members FORCE ROW LEVEL SECURITY;")
        op.execute(
            """
            CREATE POLICY organization_members_tenant_isolation ON organization_members
                USING (
                    organization_id = app_current_organization_id()
                    OR user_id = app_current_user_id()
                )
                WITH CHECK (
                    organization_id = app_current_organization_id()
                    OR user_id = app_current_user_id()
                );
            """
        )

        # organizations: accessible when bound as current org, created by current user, or user is active member
        op.execute("ALTER TABLE organizations ENABLE ROW LEVEL SECURITY;")
        op.execute("ALTER TABLE organizations FORCE ROW LEVEL SECURITY;")
        op.execute(
            """
            CREATE POLICY organizations_tenant_isolation ON organizations
                USING (
                    id = app_current_organization_id()
                    OR created_by_user_id = app_current_user_id()
                    OR EXISTS (
                        SELECT 1 FROM organization_members om
                        WHERE om.organization_id = organizations.id
                          AND om.user_id = app_current_user_id()
                          AND om.is_active = true
                    )
                )
                WITH CHECK (
                    id = app_current_organization_id()
                    OR created_by_user_id = app_current_user_id()
                );
            """
        )

        for table_name in TENANT_SCOPED_TABLES:
            op.execute(f"ALTER TABLE {table_name} ENABLE ROW LEVEL SECURITY;")
            op.execute(f"ALTER TABLE {table_name} FORCE ROW LEVEL SECURITY;")
            op.execute(
                f"""
                CREATE POLICY {table_name}_tenant_isolation ON {table_name}
                    USING (organization_id = app_current_organization_id())
                    WITH CHECK (organization_id = app_current_organization_id());
                """
            )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for table_name in TENANT_SCOPED_TABLES:
            op.execute(f"DROP POLICY IF EXISTS {table_name}_tenant_isolation ON {table_name};")
            op.execute(f"ALTER TABLE {table_name} DISABLE ROW LEVEL SECURITY;")
        op.execute("DROP POLICY IF EXISTS organizations_tenant_isolation ON organizations;")
        op.execute("ALTER TABLE organizations DISABLE ROW LEVEL SECURITY;")
        op.execute(
            "DROP POLICY IF EXISTS organization_members_tenant_isolation ON organization_members;"
        )
        op.execute("ALTER TABLE organization_members DISABLE ROW LEVEL SECURITY;")
        op.execute("DROP FUNCTION IF EXISTS app_current_user_id();")
        op.execute("DROP FUNCTION IF EXISTS app_current_organization_id();")

    op.drop_index("ix_invitations_token_hash", table_name="invitations")
    op.drop_index("ix_invitations_status", table_name="invitations")
    op.drop_index("ix_invitations_organization_id", table_name="invitations")
    op.drop_index("ix_invitations_email", table_name="invitations")
    op.drop_table("invitations")

    op.drop_index("ix_role_permissions_permission", table_name="role_permissions")
    op.drop_index("ix_role_permissions_role", table_name="role_permissions")
    op.drop_index("ix_role_permissions_organization_id", table_name="role_permissions")
    op.drop_table("role_permissions")

    op.drop_index("ix_company_settings_organization_id", table_name="company_settings")
    op.drop_index("ix_company_settings_company_id", table_name="company_settings")
    op.drop_table("company_settings")

    op.drop_index("ix_companies_organization_id", table_name="companies")
    op.drop_table("companies")

    with op.batch_alter_table("organization_members") as batch_op:
        batch_op.drop_constraint("fk_organization_members_invited_by", type_="foreignkey")
        batch_op.drop_column("joined_at")
        batch_op.drop_column("invited_by_user_id")
    op.rename_table("organization_members", "organization_memberships")

    with op.batch_alter_table("organizations") as batch_op:
        batch_op.drop_constraint("fk_organizations_created_by_user_id", type_="foreignkey")
        batch_op.drop_index("ix_organizations_created_by_user_id")
        batch_op.drop_column("created_by_user_id")
        batch_op.drop_column("fiscal_year_start_month")
        batch_op.drop_column("timezone")
        batch_op.drop_column("country")
        batch_op.drop_column("legal_name")

    with op.batch_alter_table("user_profiles") as batch_op:
        batch_op.drop_column("last_login_at")
        batch_op.drop_column("is_super_admin")
        batch_op.drop_column("email_verified")
        batch_op.drop_column("avatar_url")
        batch_op.drop_column("job_title")
        batch_op.drop_column("phone")
    op.rename_table("user_profiles", "users")
