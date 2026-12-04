"""Pass tracking and pass history routes."""

from collections.abc import Generator
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import AwareDatetime, BaseModel

from stams.api.deps import ServiceDep
from stams.api.schemas import error_responses
from stams.drivers.rotator import AzEl
from stams.tracker.history import PassRecord
from stams.tracker.status import TrackStatus

router = APIRouter(tags=["track"])

MAX_HISTORY = 500


class TrackRequest(BaseModel):
    """Choose a pass of a satellite.

    Attributes:
        norad_id: Satellite catalog number.
        aos: Acquisition of signal of the pass, matched within one second; omit it for
            the first pass that has not ended yet.
    """

    norad_id: int
    aos: AwareDatetime | None = None


@contextmanager
def _not_found() -> Generator[None]:
    """Answer 404 for an unknown satellite or pass."""
    try:
        yield
    except KeyError as err:
        raise HTTPException(status_code=404, detail=str(err.args[0])) from err


@router.get("/track")
async def get_track(service: ServiceDep) -> TrackStatus:
    """Return what the tracker is doing; ``state`` is ``idle`` before the first track."""
    return service.track_status()


@router.post("/track", status_code=201, responses=error_responses(404, 409))
async def start_track(service: ServiceDep, request: TrackRequest) -> TrackStatus:
    """Track one pass of a satellite with its rotator.

    Answers 404 for an unknown satellite or pass, and 409 while a track is running or
    the station location is not set.
    """
    with _not_found():
        return await service.start_track(request.norad_id, request.aos)


@router.delete("/track", status_code=204)
async def stop_track(service: ServiceDep) -> Response:
    """Abort the running track and halt its rotator; does nothing when none runs."""
    await service.stop_track()
    return Response(status_code=204)


@router.post("/track/preposition", responses=error_responses(404, 409))
async def preposition(service: ServiceDep, request: TrackRequest) -> AzEl:
    """Point the satellite's rotator where the pass will rise, without tracking it.

    Answers 404 for an unknown satellite or pass, 409 while a track is running or the
    station location is not set, and 422 when no rotator serves the satellite.
    """
    with _not_found():
        return await service.preposition(request.norad_id, request.aos)


@router.get("/history")
async def history(
    service: ServiceDep, limit: Annotated[int, Query(ge=1, le=MAX_HISTORY)] = 50
) -> list[PassRecord]:
    """List tracked passes, the most recently started first."""
    return await service.history.recent(limit)
