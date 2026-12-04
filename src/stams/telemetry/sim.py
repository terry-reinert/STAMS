"""Simulated telemetry source for tests, demo mode, and the UI."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from pydantic import BaseModel, Field

from stams.drivers.health import DeviceHealth, DeviceState
from stams.telemetry.base import RawFrame


def _utc_now() -> datetime:
    return datetime.now(UTC)


class SimTelemetrySettings(BaseModel):
    """Settings for :class:`SimTelemetrySource`.

    Attributes:
        interval_s: Seconds between frames.
        length: Bytes per frame.
    """

    interval_s: float = Field(default=10.0, gt=0)
    length: int = Field(default=32, ge=1, le=1024)


class SimTelemetrySource:
    """Emits a frame every ``interval_s`` seconds.

    Each frame is ``b"STAMS%06d"`` filled with the frame counter, then ``0x00`` bytes up
    to ``length``, truncated when ``length`` is shorter than the label.
    """

    settings_model = SimTelemetrySettings

    def __init__(
        self,
        name: str,
        settings: BaseModel,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        now: Callable[[], datetime] = _utc_now,
    ) -> None:
        """Create the simulated source.

        Args:
            name: Source name from the station configuration.
            settings: A :class:`SimTelemetrySettings` instance.
            sleep: Awaited between frames; tests replace it.
            now: Clock stamping each frame.

        Raises:
            TypeError: If ``settings`` is not a :class:`SimTelemetrySettings`.
        """
        if not isinstance(settings, SimTelemetrySettings):
            raise TypeError(f"{name}: expected SimTelemetrySettings, got {type(settings).__name__}")
        self.name = name
        self._settings = settings
        self._sleep = sleep
        self._now = now
        self._counter = 0
        self._health = DeviceHealth(state=DeviceState.DISCONNECTED)

    def health(self) -> DeviceHealth:
        """Return the cached connection state."""
        return self._health

    async def connect(self) -> None:
        """Mark the source connected."""
        self._health = DeviceHealth(state=DeviceState.CONNECTED)

    async def close(self) -> None:
        """Mark the source disconnected."""
        self._health = DeviceHealth(state=DeviceState.DISCONNECTED)

    async def read(self) -> RawFrame:
        """Wait ``interval_s`` and return the next numbered frame."""
        await self._sleep(self._settings.interval_s)
        self._counter += 1
        label = f"STAMS{self._counter:06d}".encode()
        raw = label.ljust(self._settings.length, b"\x00")[: self._settings.length]
        return RawFrame(received_at=self._now(), raw=raw)
