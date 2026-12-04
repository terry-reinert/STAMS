"""Satellite and pass routes."""

from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Query
from pydantic import AwareDatetime

from stams.api.deps import ServiceDep
from stams.api.schemas import SatelliteOut, error_responses
from stams.config import SatelliteConfig, Settings
from stams.errors import ConfigError
from stams.predict.passes import Pass
from stams.predict.propagate import Look
from stams.service import Service, deep_merge

router = APIRouter(tags=["catalog"])

MAX_PASS_HOURS = 168


async def _satellite_or_404(service: Service, norad_id: int) -> SatelliteOut:
    satellite = await service.catalog.satellite(norad_id)
    if satellite is None:
        raise HTTPException(status_code=404, detail=f"unknown satellite {norad_id}")
    return SatelliteOut.from_satellite(satellite)


@router.get("/satellites")
async def list_satellites(
    service: ServiceDep, query: str = "", enabled_only: bool = False
) -> list[SatelliteOut]:
    """List satellites whose name or catalog number contains ``query``."""
    found = await service.catalog.search(query, enabled_only)
    return [SatelliteOut.from_satellite(s) for s in found]


@router.get("/satellites/{norad_id}", responses=error_responses(404))
async def get_satellite(service: ServiceDep, norad_id: int) -> SatelliteOut:
    """Return one satellite."""
    return await _satellite_or_404(service, norad_id)


@router.patch("/satellites/{norad_id}", responses=error_responses(422))
async def patch_satellite(
    service: ServiceDep,
    norad_id: int,
    patch: Annotated[dict[str, Any], Body(description="Partial SatelliteConfig")],
) -> SatelliteOut:
    """Merge a partial ``SatelliteConfig`` into the satellite's configuration.

    The configuration is created when the satellite has none. ``norad_id`` cannot change.
    """
    if patch.get("norad_id", norad_id) != norad_id:
        raise ConfigError.of("norad_id", f"cannot change norad_id of satellite {norad_id}")

    def build(settings: Settings) -> dict[str, Any]:
        configs = [c.model_dump(mode="json") for c in settings.satellites]
        current = next((c for c in configs if c["norad_id"] == norad_id), None)
        if current is None:
            current = SatelliteConfig(norad_id=norad_id).model_dump(mode="json")
            configs.append(current)
        configs[configs.index(current)] = deep_merge(current, patch)
        return {"satellites": configs}

    await service.modify_settings(build)
    return await _satellite_or_404(service, norad_id)


@router.get("/passes", responses=error_responses(409))
async def list_passes(
    service: ServiceDep,
    hours: Annotated[float, Query(gt=0, le=MAX_PASS_HOURS)] = 24,
    min_elevation: float = 0,
) -> list[Pass]:
    """List predicted passes of enabled satellites, soonest first.

    Answers 409 with the field ``location`` while the station location is not set.

    Args:
        service: The running service.
        hours: Window length from now.
        min_elevation: Drop passes whose peak elevation is lower, in degrees.
    """
    found = await service.passes(timedelta(hours=hours))
    return [p for p in found if p.max_elevation_deg >= min_elevation]


@router.get("/passes/{norad_id}/path", responses=error_responses(404, 409))
async def pass_path(
    service: ServiceDep,
    norad_id: int,
    aos: AwareDatetime | None = None,
    step_s: Annotated[float, Query(ge=1, le=60)] = 10,
) -> list[Look]:
    """Sample look angles from AOS to LOS of one pass.

    Answers 404 for an unknown satellite or pass and 409 with the field ``location``
    while the station location is not set.

    Args:
        service: The running service.
        norad_id: Satellite catalog number.
        aos: Acquisition of signal of the pass; omitted for the first pass not yet over.
        step_s: Seconds between samples.
    """
    return await service.pass_path(norad_id, aos, step_s)
