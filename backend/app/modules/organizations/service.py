"""Organization, company, and company settings domain service."""

import re
import uuid

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.database import set_rls_context
from app.core.exceptions import ConflictError, NotFoundError
from app.core.security import DEFAULT_ROLE_PERMISSIONS, Permission, Role, TenantContext
from app.modules.audit.service import record_audit_log
from app.modules.organizations.models import Company, CompanySetting, Organization
from app.modules.organizations.schemas import (
    CompanyCreate,
    CompanyResponse,
    CompanySettingResponse,
    CompanySettingUpdate,
    OrganizationCreate,
    OrganizationResponse,
    OrganizationUpdate,
)
from app.modules.users.models import OrganizationMember, RolePermission, UserProfile


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or f"org-{uuid.uuid4().hex[:8]}"


def seed_organization_role_permissions(db: Session, *, organization_id: uuid.UUID) -> None:
    """Seed the default granular permission matrix for all 8 roles in an organization."""
    for role in Role:
        defaults = DEFAULT_ROLE_PERMISSIONS[role]
        for permission in Permission:
            db.add(
                RolePermission(
                    organization_id=organization_id,
                    role=role,
                    permission=permission,
                    granted=(permission in defaults),
                )
            )


def list_user_organizations(db: Session, *, user: UserProfile) -> list[OrganizationResponse]:
    rows = db.execute(
        select(Organization, OrganizationMember)
        .join(OrganizationMember, OrganizationMember.organization_id == Organization.id)
        .where(
            OrganizationMember.user_id == user.id,
            OrganizationMember.is_active.is_(True),
            Organization.is_active.is_(True),
        )
        .order_by(Organization.created_at.asc())
    ).all()

    results: list[OrganizationResponse] = []
    for org, member in rows:
        item = OrganizationResponse.model_validate(org)
        item.role = member.role.value
        results.append(item)
    return results


def create_organization(
    db: Session,
    *,
    user: UserProfile,
    payload: OrganizationCreate,
) -> OrganizationResponse:
    base_slug = _slugify(payload.slug or payload.name)
    slug = base_slug
    if db.scalar(select(Organization.id).where(Organization.slug == slug)) is not None:
        if payload.slug:
            raise ConflictError(f"Organization slug '{slug}' is already taken.")
        slug = f"{base_slug}-{uuid.uuid4().hex[:6]}"

    organization = Organization(
        name=payload.name.strip(),
        slug=slug,
        legal_name=payload.legal_name.strip() if payload.legal_name else None,
        base_currency=payload.base_currency.upper(),
        country=payload.country.upper(),
        timezone=payload.timezone.strip(),
        fiscal_year_start_month=payload.fiscal_year_start_month,
        created_by_user_id=user.id,
    )
    db.add(organization)
    db.flush()

    set_rls_context(db, user_id=user.id, organization_id=organization.id)

    membership = OrganizationMember(
        organization_id=organization.id,
        user_id=user.id,
        role=Role.ORGANIZATION_OWNER,
        invited_by_user_id=user.id,
    )
    db.add(membership)
    seed_organization_role_permissions(db, organization_id=organization.id)
    record_audit_log(
        db,
        organization_id=organization.id,
        actor_user_id=user.id,
        action="organization.created",
        resource_type="organization",
        resource_id=organization.id,
        after_state={"name": organization.name, "slug": organization.slug},
    )

    db.commit()
    db.refresh(organization)

    response = OrganizationResponse.model_validate(organization)
    response.role = Role.ORGANIZATION_OWNER.value
    return response


def get_current_organization(db: Session, *, ctx: TenantContext) -> OrganizationResponse:
    org = db.scalar(select(Organization).where(Organization.id == ctx.organization_id))
    if org is None:
        raise NotFoundError("Organization not found.")
    response = OrganizationResponse.model_validate(org)
    response.role = ctx.role.value
    return response


def update_current_organization(
    db: Session,
    *,
    ctx: TenantContext,
    payload: OrganizationUpdate,
) -> OrganizationResponse:
    org = db.scalar(select(Organization).where(Organization.id == ctx.organization_id))
    if org is None:
        raise NotFoundError("Organization not found.")

    before = {
        "name": org.name,
        "legal_name": org.legal_name,
        "base_currency": org.base_currency,
        "country": org.country,
        "timezone": org.timezone,
        "fiscal_year_start_month": org.fiscal_year_start_month,
    }
    if payload.name is not None:
        org.name = payload.name.strip()
    if payload.legal_name is not None:
        org.legal_name = payload.legal_name.strip()
    if payload.base_currency is not None:
        org.base_currency = payload.base_currency.upper()
    if payload.country is not None:
        org.country = payload.country.upper()
    if payload.timezone is not None:
        org.timezone = payload.timezone.strip()
    if payload.fiscal_year_start_month is not None:
        org.fiscal_year_start_month = payload.fiscal_year_start_month

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="organization.updated",
        resource_type="organization",
        resource_id=org.id,
        before_state=before,
        after_state={
            "name": org.name,
            "legal_name": org.legal_name,
            "base_currency": org.base_currency,
            "country": org.country,
            "timezone": org.timezone,
            "fiscal_year_start_month": org.fiscal_year_start_month,
        },
    )
    db.commit()
    db.refresh(org)
    response = OrganizationResponse.model_validate(org)
    response.role = ctx.role.value
    return response


def _build_company_response(company: Company, setting: CompanySetting | None) -> CompanyResponse:
    resp = CompanyResponse.model_validate(company)
    if setting is not None:
        resp.settings = CompanySettingResponse.model_validate(setting)
    return resp


def list_companies(db: Session, *, ctx: TenantContext) -> list[CompanyResponse]:
    rows = db.execute(
        select(Company, CompanySetting)
        .outerjoin(
            CompanySetting,
            (CompanySetting.company_id == Company.id)
            & (CompanySetting.organization_id == ctx.organization_id),
        )
        .where(Company.organization_id == ctx.organization_id)
        .order_by(Company.is_default.desc(), Company.created_at.asc())
    ).all()
    return [_build_company_response(company, setting) for company, setting in rows]


def create_company(
    db: Session,
    *,
    ctx: TenantContext,
    payload: CompanyCreate,
) -> CompanyResponse:
    code = payload.code.strip().upper()
    existing = db.scalar(
        select(Company.id).where(
            Company.organization_id == ctx.organization_id,
            Company.code == code,
        )
    )
    if existing is not None:
        raise ConflictError(f"Company code '{code}' already exists in this organization.")

    has_existing = (
        db.scalar(select(Company.id).where(Company.organization_id == ctx.organization_id))
        is not None
    )
    make_default = payload.is_default or not has_existing
    if make_default:
        db.execute(
            update(Company)
            .where(Company.organization_id == ctx.organization_id)
            .values(is_default=False)
        )

    company = Company(
        organization_id=ctx.organization_id,
        name=payload.name.strip(),
        legal_name=payload.legal_name.strip(),
        code=code,
        tax_id=payload.tax_id.strip() if payload.tax_id else None,
        pan=payload.pan.strip().upper() if payload.pan else None,
        registration_number=(
            payload.registration_number.strip() if payload.registration_number else None
        ),
        base_currency=payload.base_currency.upper(),
        country=payload.country.upper(),
        address_line1=payload.address_line1.strip() if payload.address_line1 else None,
        city=payload.city.strip() if payload.city else None,
        state=payload.state.strip() if payload.state else None,
        postal_code=payload.postal_code.strip() if payload.postal_code else None,
        is_default=make_default,
    )
    db.add(company)
    db.flush()

    settings_input = payload.settings
    setting = CompanySetting(
        organization_id=ctx.organization_id,
        company_id=company.id,
        fiscal_year_start_month=(settings_input.fiscal_year_start_month if settings_input else 4),
        accounting_method=settings_input.accounting_method if settings_input else "accrual",
        invoice_prefix=settings_input.invoice_prefix if settings_input else "INV",
        next_invoice_number=settings_input.next_invoice_number if settings_input else 1,
        gst_enabled=settings_input.gst_enabled if settings_input else True,
        tds_enabled=settings_input.tds_enabled if settings_input else True,
        require_maker_checker=(settings_input.require_maker_checker if settings_input else True),
        default_payment_terms_days=(
            settings_input.default_payment_terms_days if settings_input else 30
        ),
    )
    db.add(setting)
    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="company.created",
        resource_type="company",
        resource_id=company.id,
        after_state={"name": company.name, "code": company.code, "is_default": make_default},
    )

    db.commit()
    db.refresh(company)
    db.refresh(setting)
    return _build_company_response(company, setting)


def get_company(
    db: Session,
    *,
    ctx: TenantContext,
    company_id: uuid.UUID,
) -> CompanyResponse:
    row = db.execute(
        select(Company, CompanySetting)
        .outerjoin(
            CompanySetting,
            (CompanySetting.company_id == Company.id)
            & (CompanySetting.organization_id == ctx.organization_id),
        )
        .where(
            Company.id == company_id,
            Company.organization_id == ctx.organization_id,
        )
    ).first()
    if row is None:
        raise NotFoundError("Company not found in this organization.")
    return _build_company_response(row[0], row[1])


def update_company_settings(
    db: Session,
    *,
    ctx: TenantContext,
    company_id: uuid.UUID,
    payload: CompanySettingUpdate,
) -> CompanySettingResponse:
    setting = db.scalar(
        select(CompanySetting).where(
            CompanySetting.company_id == company_id,
            CompanySetting.organization_id == ctx.organization_id,
        )
    )
    if setting is None:
        raise NotFoundError("Company settings not found in this organization.")

    before = {
        "accounting_method": setting.accounting_method,
        "invoice_prefix": setting.invoice_prefix,
        "require_maker_checker": setting.require_maker_checker,
    }
    for field in (
        "fiscal_year_start_month",
        "accounting_method",
        "invoice_prefix",
        "next_invoice_number",
        "gst_enabled",
        "tds_enabled",
        "require_maker_checker",
        "default_payment_terms_days",
    ):
        value = getattr(payload, field)
        if value is not None:
            setattr(setting, field, value)

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="company_settings.updated",
        resource_type="company_settings",
        resource_id=setting.id,
        before_state=before,
        after_state={
            "accounting_method": setting.accounting_method,
            "invoice_prefix": setting.invoice_prefix,
            "require_maker_checker": setting.require_maker_checker,
        },
    )
    db.commit()
    db.refresh(setting)
    return CompanySettingResponse.model_validate(setting)


def verify_company_in_org(
    db: Session,
    *,
    organization_id: uuid.UUID,
    company_id: uuid.UUID | None,
) -> uuid.UUID | None:
    """Ensure an optional caller-supplied company_id belongs to the active organization."""
    if company_id is None:
        return None
    exists = db.scalar(
        select(Company.id).where(
            Company.id == company_id,
            Company.organization_id == organization_id,
        )
    )
    if exists is None:
        raise NotFoundError("Company not found in this organization.")
    return exists
