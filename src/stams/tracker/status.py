"""Tracker states, the status snapshot it publishes, and the busy and idle errors."""

from enum import StrEnum

from pydantic import AwareDatetime, BaseModel

from stams.config import TuningMode
from stams.drivers.rotator import AzEl
from stams.predict.propagate import Look
from stams.tracker.path import PathMode


class TrackState(StrEnum):
    """Where the tracker is in a pass."""

    IDLE = "idle"
    ARMED = "armed"
    PREPOSITIONING = "prepositioning"
    TRACKING = "tracking"
    PARKING = "parking"
    DONE = "done"
    ABORTED = "aborted"


class TrackOrigin(StrEnum):
    """Who started a track."""

    MANUAL = "manual"
    SCHEDULER = "scheduler"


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
        cal_down_hz: Downlink calibration offset in hertz of the running radio step; None
            when the track tunes no radios or none runs.
        cal_up_hz: Uplink calibration offset in hertz, None under the same conditions.
        tuning: Which links Doppler correction retunes: as set when the running track
            started, else the current setting.
        origin: Who started the track.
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
    cal_down_hz: int | None
    cal_up_hz: int | None
    origin: TrackOrigin = TrackOrigin.MANUAL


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
