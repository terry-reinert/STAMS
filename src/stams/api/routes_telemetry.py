"""Telemetry frame and decoder routes."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from stams.api.deps import ServiceDep
from stams.api.schemas import error_responses
from stams.telemetry.store import TelemetryRecord
from stams.telemetry.telemetry import DecoderOut

MAX_FRAMES = 500

router = APIRouter(tags=["telemetry"])


@router.get("/telemetry")
async def list_telemetry(
    service: ServiceDep,
    limit: Annotated[int, Query(ge=1, le=MAX_FRAMES)] = 50,
    pass_id: Annotated[int | None, Query(ge=1)] = None,
) -> list[TelemetryRecord]:
    """List stored telemetry frames, newest first, optionally only those of one pass."""
    return await service.telemetry_frames(limit, pass_id)


@router.get("/decoders")
async def list_decoders(service: ServiceDep) -> list[DecoderOut]:
    """List every configured decoder with its connection health."""
    return service.decoders()


@router.post("/decoders/{name}/test", responses=error_responses(404))
async def test_decoder(service: ServiceDep, name: str) -> DecoderOut:
    """Disconnect and reconnect one decoder, then report its health."""
    try:
        await service.retest_decoder(name)
    except KeyError as err:
        raise HTTPException(status_code=404, detail=str(err.args[0])) from err
    return next(d for d in service.decoders() if d.config.name == name)
