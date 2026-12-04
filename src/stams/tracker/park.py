"""Deciding when a native park whose home the driver does not report has finished."""

from enum import StrEnum

from stams.config import TrackerConfig
from stams.drivers.rotator import AzEl
from stams.tracker.watchdog import MotionWindow, seconds_text, separation_deg

PARK_DWELL_SECONDS = 2.0


class ParkProgress(StrEnum):
    """Where a park with an unreported home stands after a readback."""

    MOVING = "moving"
    SETTLED = "settled"
    UNVERIFIED = "unverified"


class ParkSettle:
    """Verifies a park with an unreported home by motion alone.

    The first readback is the start position. The park counts as settled only after
    some readback has moved more than ``stall_min_motion_deg`` from it, and once the
    readbacks over ``PARK_DWELL_SECONDS`` span less than that on both axes. With no
    such motion within ``stall_seconds`` of the park, the park is unverified: a rotator
    already at home and a jammed one look the same.
    """

    def __init__(self, *, parked_at: float, min_motion_deg: float, timeout_seconds: float) -> None:
        """Start watching a park.

        Args:
            parked_at: Monotonic time in seconds the park was sent.
            min_motion_deg: Least per-axis motion that counts as moving.
            timeout_seconds: How long to wait for motion before giving up.
        """
        self._parked_at = parked_at
        self._min_motion_deg = min_motion_deg
        self._timeout_seconds = timeout_seconds
        self._start: AzEl | None = None
        self._moved = False
        self._window = MotionWindow(PARK_DWELL_SECONDS)

    @classmethod
    def from_config(cls, config: TrackerConfig, parked_at: float) -> ParkSettle:
        """Watch a park with the tracker settings' motion threshold and stall time."""
        return cls(
            parked_at=parked_at,
            min_motion_deg=config.stall_min_motion_deg,
            timeout_seconds=config.stall_seconds,
        )

    @property
    def unverified_reason(self) -> str:
        """The reason recorded when no motion was seen."""
        return f"park unverified: no motion in {seconds_text(self._timeout_seconds)} s"

    def observe(self, now: float, readback: AzEl) -> ParkProgress:
        """Record a readback and report where the park stands.

        Args:
            now: Monotonic time in seconds.
            readback: Position the rotator reported.
        """
        if self._start is None:
            self._start = readback
        if separation_deg(self._start, readback) > self._min_motion_deg:
            self._moved = True
        self._window.add(now, readback)
        if self._moved:
            if self._window.still(now, self._min_motion_deg):
                return ParkProgress.SETTLED
        elif now - self._parked_at >= self._timeout_seconds:
            return ParkProgress.UNVERIFIED
        return ParkProgress.MOVING
