"""API v1 router aggregating health and modular domain routers."""

from fastapi import APIRouter

from app.api.health import router as health_router
from app.modules.accounting.router import router as accounting_router
from app.modules.approvals.router import router as approvals_router
from app.modules.audit.router import router as audit_router
from app.modules.authentication.router import router as authentication_router
from app.modules.base import create_module_router
from app.modules.documents.router import router as documents_router
from app.modules.gst.router import router as gst_router
from app.modules.integrations.router import router as integrations_router
from app.modules.notifications.router import router as notifications_router
from app.modules.organizations.router import router as organizations_router
from app.modules.payroll.router import router as payroll_router
from app.modules.reconciliation.router import router as reconciliation_router
from app.modules.reporting.router import router as reporting_router
from app.modules.tds.router import router as tds_router
from app.modules.users.router import router as users_router
from app.modules.work_orders.router import router as work_orders_router
from app.modules.workflows.router import router as workflows_router

api_v1_router = APIRouter()
api_v1_router.include_router(health_router)
api_v1_router.include_router(
    create_module_router(
        "authentication",
        "Supabase Auth JWT verification and session context resolution.",
    )
)

for module_router in (
    authentication_router,
    organizations_router,
    users_router,
    accounting_router,
    documents_router,
    gst_router,
    integrations_router,
    workflows_router,
    approvals_router,
    reconciliation_router,
    notifications_router,
    payroll_router,
    reporting_router,
    tds_router,
    work_orders_router,
    audit_router,
):
    api_v1_router.include_router(module_router)
