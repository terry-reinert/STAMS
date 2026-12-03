"""Settings routes."""

from typing import Annotated, Any

from fastapi import APIRouter, Body

from stams.api.deps import ServiceDep
from stams.api.schemas import error_responses
from stams.config import Settings

router = APIRouter(tags=["settings"])


@router.get("/settings")
async def get_settings(service: ServiceDep) -> Settings:
    """Return the current settings."""
    return service.settings


@router.patch("/settings", responses=error_responses(422))
async def patch_settings(
    service: ServiceDep, patch: Annotated[dict[str, Any], Body(description="Partial Settings")]
) -> Settings:
    """Merge a partial settings document, validate, save, and apply it.

    Objects merge recursively; lists and scalars replace. An invalid result returns 422
    with the offending ``field``.
    """
    return await service.update_settings(patch)
