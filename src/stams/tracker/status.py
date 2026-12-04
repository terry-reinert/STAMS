"""Tracker states, the status snapshot it publishes, and the busy and idle errors."""

from enum import StrEnum

from pydantic import AwareDatetime, BaseModel

from stams.config import TuningMode
from stams.drivers.rotator import AzEl
from stams.predict.propagate import Look
from stams.tracker.path import PathMode
from stams.tracker.radio_step import RadioStep
from stams.tracker.track import Track


class TrackState(StrEnum):
    """Where the tracker is in a pass."""

    IDLE = "idle"
    ARMED = "armed"
    PREPOSITIONING = "prepositioning"
    TRACKING = "tracking"
    PARKING = "parking"
    DONE = "done"
    ABORTED = "aborted"


ACTIVE_STATES = frozenset(
    {TrackState.ARMED, TrackState.PREPOSITIONING, TrackState.TRACKING, TrackState.PARKING}
)


class TrackStatus(BaseModel):
    """What the tracker is doing, as published in ``track.state`` and ``track.tick`` events.

    Attributes:
        state: Current state.
        norad_id: Satellite being tracked, if any.
        name: Satellite name.
        aos: Predicted acquisition of signal.
        los: Predicted loss of signal.
        max_elevation_deg: Predicted peak elevation.
        rotator: Rotator used for the pass, or None when the pass runs without one.
        path_mode: How look angles map to rotator positions; None without a rotator.
        crosses_stop: The track passes through the rotator's end stop.
        commanded: Last position sent to the rotator, in the antenna frame.
        readback: Last position read from the rotator, in the antenna frame.
        look: Most recent look angles while tracking.
        command_count: Rotator commands sent during the pass.
        reason: Why the track ended.
        pass_id: Pass history record id.
        transponder_uuid: Transponder worked during the pass, if any.
        uplink: Radio transmitting for the pass, if any.
        downlink: Primary receiver for the pass, if any.
        followers: Other receivers tuned to the same downlink.
        f_down_sat: Satellite-frame downlink in hertz from the last tuning decision.
        f_up_sat: Satellite-frame uplink in hertz from the last tuning decision.
        f_down_radio: Receive frequency in hertz from the last tuning decision.
        f_up_radio: Transmit frequency in hertz from the last tuning decision.
        retune_count: Radio retunes sent during the pass.
        tuning: Which links Doppler correction retunes, as set when the track started.
    """

    state: TrackState
    norad_id: int | None
    name: str | None
    aos: AwareDatetime | None
    los: AwareDatetime | None
    max_elevation_deg: float | None
    rotator: str | None
    path_mode: PathMode | None
    crosses_stop: bool
    commanded: AzEl | None
    readback: AzEl | None
    look: Look | None
    command_count: int
    reason: str | None
    pass_id: int | None
    transponder_uuid: str | None
    uplink: str | None
    downlink: str | None
    followers: list[str]
    f_down_sat: int | None
    f_up_sat: int | None
    f_down_radio: int | None
    f_up_radio: int | None
    retune_count: int
    tuning: TuningMode


def snapshot(  # noqa: PLR0913 - keyword-only parts of the snapshot
    *,
    state: TrackState,
    track: Track | None,
    step: RadioStep | None,
    readback: AzEl | None,
    look: Look | None,
    reason: str | None,
    tuning: TuningMode,
) -> TrackStatus:
    """Build the published status from the tracker's parts.

    Args:
        state: Current state.
        track: The current or last track, if any.
        step: The radio step of that track, if it tunes radios.
        readback: Last rotator readback in the antenna frame.
        look: Most recent look angles.
        reason: Why the track ended.
        tuning: Tuning mode snapshotted when the track started.

    Returns:
        The status.
    """
    p = track.p if track is not None else None
    control = track.control if track is not None else None
    plan = track.plan if track is not None else None
    transponder = track.transponder if track is not None else None
    radios = step.radios if step is not None else None
    last = step.last if step is not None else None
    return TrackStatus(
        state=state,
        norad_id=p.norad_id if p is not None else None,
        name=p.name if p is not None else None,
        aos=p.aos if p is not None else None,
        los=p.los if p is not None else None,
        max_elevation_deg=p.max_elevation_deg if p is not None else None,
        rotator=control.name if control is not None else None,
        path_mode=plan.mode if plan is not None else None,
        crosses_stop=plan.crosses_stop if plan is not None else False,
        commanded=control.commanded if control is not None else None,
        readback=readback,
        look=look,
        command_count=control.command_count if control is not None else 0,
        reason=reason,
        pass_id=track.pass_id if track is not None else None,
        transponder_uuid=transponder.uuid if transponder is not None else None,
        uplink=radios.uplink if radios is not None else None,
        downlink=radios.downlink if radios is not None else None,
        followers=list(radios.followers) if radios is not None else [],
        f_down_sat=last.f_down_sat if last is not None else None,
        f_up_sat=last.f_up_sat if last is not None else None,
        f_down_radio=last.f_down_radio if last is not None else None,
        f_up_radio=last.f_up_radio if last is not None else None,
        retune_count=radios.retune_count if radios is not None else 0,
        tuning=tuning,
    )


class TrackBusy(RuntimeError):  # noqa: N818 - names the condition, like LocationUnset
    """A track is already running."""

    def __init__(self) -> None:
        """Create the error."""
        super().__init__("a track is already running")


class TrackIdle(RuntimeError):  # noqa: N818 - names the condition, like TrackBusy
    """No running track has radios to tune."""

    def __init__(self, message: str = "no track is running") -> None:
        """Create the error.

        Args:
            message: Why there is nothing to tune.
        """
        super().__init__(message)
