"""Stall detection for rotator tracking."""

from collections import deque

from stams.config import TrackerConfig
from stams.drivers.rotator import AzEl


def _seconds_text(seconds: float) -> str:
    """Render a duration as an integer when whole, otherwise as given."""
    return str(int(seconds)) if seconds.is_integer() else str(seconds)


def _separation_deg(a: AzEl, b: AzEl) -> float:
    """Return the larger of the per-axis absolute differences."""
    return max(
        abs(a.azimuth_deg - b.azimuth_deg),
        abs(a.elevation_deg - b.elevation_deg),
    )


class StallWatchdog:
    """Trips when the rotator stops making progress or stops answering.

    While the readback is more than ``stall_deg`` from the commanded position,
    readbacks are kept for ``stall_seconds``. Once that window is full and the
    largest per-axis motion inside it is below ``stall_min_motion_deg``, the
    watchdog trips. A tripped watchdog stays tripped until ``reset``.
    """

    def __init__(
        self,
        *,
        stall_deg: float,
        stall_min_motion_deg: float,
        stall_seconds: float,
    ) -> None:
        """Create a watchdog.

        Args:
            stall_deg: Distance from the commanded position that counts as arrived.
            stall_min_motion_deg: Least per-axis motion that counts as progress.
            stall_seconds: Window length, and how long readback failures may last.
        """
        self._stall_deg = stall_deg
        self._min_motion_deg = stall_min_motion_deg
        self._stall_seconds = stall_seconds
        self._window: deque[tuple[float, AzEl]] = deque()
        self._failing_since: float | None = None
        self._reason: str | None = None

    @classmethod
    def from_config(cls, config: TrackerConfig) -> StallWatchdog:
        """Create a watchdog from the tracker settings' stall thresholds."""
        return cls(
            stall_deg=config.stall_deg,
            stall_min_motion_deg=config.stall_min_motion_deg,
            stall_seconds=config.stall_seconds,
        )

    @property
    def reason(self) -> str | None:
        """Why the watchdog tripped, or None while it has not."""
        return self._reason

    def reset(self) -> None:
        """Clear the window, the failure clock, and any trip."""
        self._window.clear()
        self._failing_since = None
        self._reason = None

    def arrived(self, commanded: AzEl, readback: AzEl) -> bool:
        """Report whether a readback is within ``stall_deg`` of the commanded position."""
        return _separation_deg(commanded, readback) <= self._stall_deg

    def observe(self, now: float, commanded: AzEl, readback: AzEl) -> bool:
        """Record a successful readback.

        Args:
            now: Monotonic time in seconds.
            commanded: Position the rotator was last told to go to.
            readback: Position the rotator reported.

        Returns:
            True once tripped, and on every call until ``reset``.
        """
        if self._reason is not None:
            return True
        self._failing_since = None
        if self.arrived(commanded, readback):
            self._window.clear()
            return False
        self._window.append((now, readback))
        self._drop_expired(now)
        if self._window_stalled(now):
            self._reason = (
                f"no progress toward az {commanded.azimuth_deg} "
                f"el {commanded.elevation_deg} for {_seconds_text(self._stall_seconds)} s"
            )
        return self._reason is not None

    def readback_failed(self, now: float) -> bool:
        """Record a failed readback.

        Args:
            now: Monotonic time in seconds.

        Returns:
            True once failures have lasted ``stall_seconds``, and until ``reset``.
        """
        if self._reason is not None:
            return True
        if self._failing_since is None:
            self._failing_since = now
        if now - self._failing_since >= self._stall_seconds:
            self._reason = f"readback failed for {_seconds_text(self._stall_seconds)} s"
        return self._reason is not None

    def _drop_expired(self, now: float) -> None:
        """Drop samples older than the window, keeping one at or before its start."""
        cutoff = now - self._stall_seconds
        while len(self._window) > 1 and self._window[1][0] <= cutoff:
            self._window.popleft()

    def _window_stalled(self, now: float) -> bool:
        """Report whether the full window shows less than the minimum motion."""
        if now - self._window[0][0] < self._stall_seconds:
            return False
        azimuths = [sample.azimuth_deg for _, sample in self._window]
        elevations = [sample.elevation_deg for _, sample in self._window]
        motion = max(max(azimuths) - min(azimuths), max(elevations) - min(elevations))
        return motion < self._min_motion_deg
