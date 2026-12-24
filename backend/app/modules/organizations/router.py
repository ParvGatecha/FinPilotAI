"""Organizations and companies API router."""

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import (
    Permission,
    TenantContext,
    get_current_tenant_context,
    get_current_user,
    require_permission,
)
from app.modules.organizations import service
from app.modules.organizations.schemas import (
    CompanyCreate,
    CompanyResponse,
    CompanySettingResponse,
    CompanySettingUpdate,
    OrganizationCreate,
    OrganizationResponse,
    OrganizationUpdate,
)
from app.modules.users.models import UserProfile

router = APIRouter(prefix="/organizations", tags=["organizations"])


@router.get("/status")
def get_module_status() -> dict[str, str]:
    return {
        "module": "organizations",
        "status": "active",
        "description": "Multi-tenant organizations, companies, and company settings.",
    }


@router.get("", response_model=list[OrganizationResponse])
def list_my_organizations(
    current_user: UserProfile = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[OrganizationResponse]:
    return service.list_user_organizations(db, user=current_user)


@router.post("", response_model=OrganizationResponse, status_code=status.HTTP_201_CREATED)
def create_organization(
    payload: OrganizationCreate,
    current_user: UserProfile = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrganizationResponse:
    return service.create_organization(db, user=current_user, payload=payload)


@router.get("/current", response_model=OrganizationResponse)
def get_current_organization(
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> OrganizationResponse:
    return service.get_current_organization(db, ctx=ctx)


@router.patch("/current", response_model=OrganizationResponse)
def update_current_organization(
    payload: OrganizationUpdate,
    ctx: TenantContext = Depends(require_permission(Permission.ORGANIZATION_SETTINGS_MANAGE)),
    db: Session = Depends(get_db),
) -> OrganizationResponse:
    return service.update_current_organization(db, ctx=ctx, payload=payload)


@router.get("/current/companies", response_model=list[CompanyResponse])
def list_companies(
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> list[CompanyResponse]:
    return service.list_companies(db, ctx=ctx)


@router.post(
    "/current/companies",
    response_model=CompanyResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_company(
    payload: CompanyCreate,
    ctx: TenantContext = Depends(require_permission(Permission.ORGANIZATION_SETTINGS_MANAGE)),
    db: Session = Depends(get_db),
) -> CompanyResponse:
    return service.create_company(db, ctx=ctx, payload=payload)


@router.get("/current/companies/{company_id}", response_model=CompanyResponse)
def get_company(
    company_id: uuid.UUID,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: Session = Depends(get_db),
) -> CompanyResponse:
    return service.get_company(db, ctx=ctx, company_id=company_id)


@router.patch(
    "/current/companies/{company_id}/settings",
    response_model=CompanySettingResponse,
)
def update_company_settings(
    company_id: uuid.UUID,
    payload: CompanySettingUpdate,
    ctx: TenantContext = Depends(require_permission(Permission.ORGANIZATION_SETTINGS_MANAGE)),
    db: Session = Depends(get_db),
) -> CompanySettingResponse:
    return service.update_company_settings(db, ctx=ctx, company_id=company_id, payload=payload)
