"""Shared module scaffold utilities for the FinPilot AI modular monolith."""

from fastapi import APIRouter
from pydantic import BaseModel


class ModuleStatusResponse(BaseModel):
    """Standard status payload for scaffolded domain modules."""

    module: str
    status: str
    description: str


def create_module_router(module_name: str, description: str) -> APIRouter:
    """Create a domain module APIRouter with a foundation status endpoint."""
    router = APIRouter(prefix=f"/{module_name}", tags=[module_name])

    @router.get("/status", response_model=ModuleStatusResponse)
    def get_module_status() -> ModuleStatusResponse:
        return ModuleStatusResponse(
            module=module_name,
            status="foundation_ready",
            description=description,
        )

    return router
