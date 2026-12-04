"""Pass tracking and pass history routes."""

from typing import Annotated

from fastapi import APIRouter, Query, Response
from pydantic import AwareDatetime, BaseModel, Field

from stams.api.deps import ServiceDep
from stams.api.schemas import error_responses
from stams.config import MAX_CALIBRATION_HZ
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


class TrackStart(TrackRequest):
    """Choose a pass of a satellite and the transponder to work.

    Attributes:
        transponder: Uuid of the transponder to tune the radios to; omit it for the
            satellite's default transponder.
        preempt: Stop a running track the scheduler started and start this one.
    """

    transponder: str | None = None
    preempt: bool = False


class DialRequest(BaseModel):
    """Move the satellite-frame downlink of the running track.

    Attributes:
        f_down_sat_hz: New satellite-frame downlink in hertz, greater than 0.
    """

    f_down_sat_hz: int = Field(gt=0)


class CalibrationRequest(BaseModel):
    """Radio offsets for the running track's transponder.

    Attributes:
        cal_down_hz: Offset in hertz added to the receive frequency, at most 50 kHz either way.
        cal_up_hz: Offset in hertz added to the transmit frequency, at most 50 kHz either way.
    """

    cal_down_hz: int = Field(ge=-MAX_CALIBRATION_HZ, le=MAX_CALIBRATION_HZ)
    cal_up_hz: int = Field(ge=-MAX_CALIBRATION_HZ, le=MAX_CALIBRATION_HZ)


@router.get("/track")
async def get_track(service: ServiceDep) -> TrackStatus:
    """Return what the tracker is doing; ``state`` is ``idle`` before the first track."""
    return service.track_status()


@router.post("/track", status_code=201, responses=error_responses(404, 409))
async def start_track(service: ServiceDep, request: TrackStart) -> TrackStatus:
    """Track one pass of a satellite with its rotator, Doppler-tuning its radios.

    Answers 404 for an unknown satellite, pass, or transponder, and 409 while a track
    is running or the station location is not set. With ``preempt``, a running track that
    the scheduler started is stopped and replaced; one the operator started still answers 409.
    """
    return await service.start_track(
        request.norad_id, request.aos, request.transponder, preempt=request.preempt
    )


@router.patch("/track/dial", responses=error_responses(409))
async def set_dial(service: ServiceDep, request: DialRequest) -> TrackStatus:
    """Move the running track's satellite-frame downlink and reply with the next tick's status.

    Answers 409 when no track is running, the pass is over, or the running track tunes
    no radios, and 422 when the frequency is more than 50 kHz outside the transponder's
    downlink.
    """
    return await service.set_dial(request.f_down_sat_hz)


@router.patch("/track/calibration", responses=error_responses(409))
async def set_calibration(service: ServiceDep, request: CalibrationRequest) -> TrackStatus:
    """Save radio offsets for the running track's transponder and reply with the next tick's status.

    The offsets are stored in ``stams.toml`` as the transponder's override. Answers 409
    when no track is running, the pass is over, or the running track tunes no radios,
    and 422 for an offset beyond 50 kHz either way.
    """
    return await service.set_calibration(request.cal_down_hz, request.cal_up_hz)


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
    return await service.preposition(request.norad_id, request.aos)


@router.get("/history")
async def history(
    service: ServiceDep, limit: Annotated[int, Query(ge=1, le=MAX_HISTORY)] = 50
) -> list[PassRecord]:
    """List tracked passes, the most recently started first."""
    return await service.history.recent(limit)
