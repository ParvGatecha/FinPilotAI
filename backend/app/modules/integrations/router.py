"""Integrations module router aggregating ERP connectors including Tally Prime."""

from fastapi import APIRouter, Depends

from app.core.security import Permission, TenantContext, require_permission
from app.modules.integrations.tally.router import router as tally_router

router = APIRouter(prefix="/integrations", tags=["integrations"])
router.include_router(tally_router)


@router.get("/status")
def get_module_status() -> dict[str, str]:
    return {
        "module": "integrations",
        "status": "active",
        "description": (
            "External accounting ERP connectors and Tally Agent synchronization endpoints."
        ),
    }


@router.put("/settings")
def manage_integrations_guard(
    ctx: TenantContext = Depends(require_permission(Permission.INTEGRATIONS_MANAGE)),
) -> dict[str, str]:
    return {
        "organization_id": str(ctx.organization_id),
        "permission": Permission.INTEGRATIONS_MANAGE.value,
    }
