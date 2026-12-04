"""Source status and plugin schema routes."""

from typing import Any

from fastapi import APIRouter, HTTPException

from stams.api.deps import ServiceDep
from stams.api.schemas import error_responses
from stams.catalog.models import SourceStatus
from stams.service import Service
from stams.sources.registry import (
    ELEMENT_SOURCES,
    RADIOS,
    ROTATORS,
    TELEMETRY_SOURCES,
    TRANSPONDER_SOURCES,
    load_plugins,
)

router = APIRouter(tags=["sources"])


def _schemas(group: str) -> dict[str, Any]:
    plugins: dict[str, Any] = load_plugins(group)
    return {name: cls.settings_model.model_json_schema() for name, cls in plugins.items()}


async def _status_of(service: Service, name: str) -> SourceStatus:
    for status in await service.refresh.statuses():
        if status.name == name:
            return status
    raise HTTPException(status_code=404, detail=f"no status recorded for source {name!r}")


@router.get("/sources")
async def list_sources(service: ServiceDep) -> list[SourceStatus]:
    """List the recorded status of every source that has run, with its fetch interval."""
    return await service.refresh.statuses()


@router.post("/sources/{name}/refresh", responses=error_responses(404))
async def refresh_source(service: ServiceDep, name: str) -> SourceStatus:
    """Run a source now, ignoring its interval but not a halt."""
    try:
        await service.refresh.refresh_now(name)
    except KeyError as err:
        raise HTTPException(status_code=404, detail=str(err.args[0])) from err
    return await _status_of(service, name)


@router.post("/sources/{name}/clear", responses=error_responses(404))
async def clear_source(service: ServiceDep, name: str) -> SourceStatus:
    """Clear a source's halt so the refresh loop tries it again."""
    try:
        await service.refresh.clear_halt(name)
    except KeyError as err:
        raise HTTPException(status_code=404, detail=str(err.args[0])) from err
    return await _status_of(service, name)


@router.get("/schema/drivers")
async def driver_schemas() -> dict[str, dict[str, Any]]:
    """Return the JSON schema of every radio and rotator driver's settings."""
    return {"radios": _schemas(RADIOS), "rotators": _schemas(ROTATORS)}


@router.get("/schema/sources")
async def source_schemas() -> dict[str, dict[str, Any]]:
    """Return the JSON schema of every element and transponder source's settings."""
    return {
        "element_sources": _schemas(ELEMENT_SOURCES),
        "transponder_sources": _schemas(TRANSPONDER_SOURCES),
    }


@router.get("/schema/decoders")
async def decoder_schemas() -> dict[str, dict[str, Any]]:
    """Return the JSON schema of every telemetry decoder source's settings."""
    return _schemas(TELEMETRY_SOURCES)
