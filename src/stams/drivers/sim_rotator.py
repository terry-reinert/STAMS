"""In-memory rotator for tests, demo mode, and the UI."""

import time
from collections.abc import Callable

from pydantic import BaseModel, Field

from stams.drivers.health import DeviceHealth, DeviceState
from stams.drivers.rotator import AzEl, RotatorCapabilities


class SimRotatorSettings(BaseModel):
    """Settings for :class:`SimRotator`.

    Attributes:
        slew_deg_s: Slew rate on each axis in degrees per second.
        az_max_deg: Highest reachable azimuth.
        el_max_deg: Highest reachable elevation.
    """

    slew_deg_s: float = Field(default=6.0, gt=0)
    az_max_deg: float = Field(default=450, gt=0)
    el_max_deg: float = Field(default=180, gt=0)


def _step(current: float, target: float, limit: float) -> float:
    delta = target - current
    return target if abs(delta) <= limit else current + limit * (1 if delta > 0 else -1)


class SimRotator:
    """Simulated rotator that slews toward its target as the clock advances."""

    settings_model = SimRotatorSettings

    def __init__(
        self,
        name: str,
        settings: BaseModel,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Create the simulated rotator.

        Args:
            name: Device name from the station configuration.
            settings: A :class:`SimRotatorSettings` instance.
            clock: Monotonic time source in seconds.

        Raises:
            TypeError: If ``settings`` is not a :class:`SimRotatorSettings`.
        """
        if not isinstance(settings, SimRotatorSettings):
            raise TypeError(f"{name}: expected SimRotatorSettings, got {type(settings).__name__}")
        self.name = name
        self._settings = settings
        self._clock = clock
        self.capabilities = RotatorCapabilities(
            az_min_deg=0,
            az_max_deg=settings.az_max_deg,
            el_min_deg=0,
            el_max_deg=settings.el_max_deg,
            resolution_deg=0.1,
            has_park=True,
        )
        self._az = 0.0
        self._el = 0.0
        self._target = AzEl(azimuth_deg=0, elevation_deg=0)
        self._last_time = clock()
        self._jammed = False
        self._health = DeviceHealth(state=DeviceState.DISCONNECTED)

    @property
    def target(self) -> AzEl:
        """The last commanded position, after clamping to the rotator limits."""
        return self._target

    def _require_connected(self) -> None:
        if self._health.state is not DeviceState.CONNECTED:
            raise RuntimeError("not connected")

    def _advance(self) -> None:
        now = self._clock()
        elapsed = now - self._last_time
        if elapsed <= 0:
            return
        self._last_time = now
        if self._jammed:
            return
        limit = self._settings.slew_deg_s * elapsed
        self._az = _step(self._az, self._target.azimuth_deg, limit)
        self._el = _step(self._el, self._target.elevation_deg, limit)

    def _position(self) -> AzEl:
        return AzEl(azimuth_deg=self._az, elevation_deg=self._el)

    def _refresh_health(self) -> None:
        value = f"az={self._az:.1f} el={self._el:.1f}"
        self._health = self._health.model_copy(update={"last_value": value})

    async def connect(self) -> None:
        """Mark the rotator connected."""
        self._last_time = self._clock()
        self._health = DeviceHealth(state=DeviceState.CONNECTED)
        self._refresh_health()

    async def close(self) -> None:
        """Mark the rotator disconnected."""
        self._health = DeviceHealth(state=DeviceState.DISCONNECTED)

    async def get_position(self) -> AzEl:
        """Advance the simulation to now and return the pointing direction."""
        self._require_connected()
        self._advance()
        self._refresh_health()
        return self._position()

    async def set_position(self, target: AzEl) -> None:
        """Set a new target, clamped to the rotator limits; clears a jam."""
        self._require_connected()
        self._advance()
        self._jammed = False
        self._target = AzEl(
            azimuth_deg=min(max(target.azimuth_deg, 0.0), self._settings.az_max_deg),
            elevation_deg=min(max(target.elevation_deg, 0.0), self._settings.el_max_deg),
        )

    async def stop(self) -> None:
        """Hold the current position."""
        self._require_connected()
        self._advance()
        self._target = self._position()

    async def park(self) -> AzEl | None:
        """Drive to azimuth 0, elevation 0.

        Returns:
            The home position.
        """
        home = AzEl(azimuth_deg=0, elevation_deg=0)
        await self.set_position(home)
        return home

    def health(self) -> DeviceHealth:
        """Return the current connection health."""
        return self._health

    def jam(self) -> None:
        """Freeze motion until the next :meth:`set_position`."""
        self._advance()
        self._jammed = True
