"""Tracker states, the status snapshot it publishes, and the busy error."""

from enum import StrEnum

from pydantic import AwareDatetime, BaseModel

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


class TrackBusy(RuntimeError):  # noqa: N818 - names the condition, like LocationUnset
    """A track is already running."""

    def __init__(self) -> None:
        """Create the error."""
        super().__init__("a track is already running")
