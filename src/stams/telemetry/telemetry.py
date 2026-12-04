"""The running set of decoders and the filing of their frames against the current pass."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from pydantic import BaseModel

from stams.api.events import EventHub
from stams.config import DecoderConfig, Settings, validate_decoders
from stams.drivers.health import DeviceHealth, DeviceState
from stams.telemetry.base import RawFrame
from stams.telemetry.store import TelemetryRecord, TelemetryStore
from stams.telemetry.supervisor import DecoderSupervisor, HealthCallback
from stams.tracker.status import ACTIVE_STATES, TrackStatus


class DecoderOut(BaseModel):
    """A configured decoder with its connection health."""

    config: DecoderConfig
    health: DeviceHealth


def build_decoders(
    settings: Settings,
    sources: Mapping[str, type],
    *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> list[DecoderSupervisor]:
    """Build one supervisor per configured decoder, none started.

    Disabled decoders are included so they can be listed and enabled later.

    Args:
        settings: Settings whose ``decoders`` are built.
        sources: Telemetry source classes by driver name.
        sleep: Awaitable sleep handed to every supervisor.

    Raises:
        ConfigError: A decoder name repeats, a driver is unknown, or settings are invalid.
    """
    validate_decoders(settings, sources)
    return [
        DecoderSupervisor(config, sources[config.driver], index=index, sleep=sleep)
        for index, config in enumerate(settings.decoders)
    ]


class Telemetry:
    """Owns the decoder supervisors, files each frame against the current pass, and stores it."""

    def __init__(
        self,
        decoders: list[DecoderSupervisor],
        store: TelemetryStore,
        events: EventHub,
        track: Callable[[], TrackStatus],
    ) -> None:
        """Create the component without starting any decoder.

        Args:
            decoders: Every configured decoder, enabled or not.
            store: Where frames are written.
            events: Receives a ``telemetry.frame`` event per stored frame.
            track: Returns the tracker's current status.
        """
        self.decoders = decoders
        self._store = store
        self._events = events
        self._track = track
        self._health_callbacks: list[HealthCallback] = []

    def on_health(self, callback: HealthCallback) -> None:
        """Register a health callback on every decoder, present and future."""
        self._health_callbacks.append(callback)
        for decoder in self.decoders:
            decoder.on_health(callback)

    async def start(self) -> None:
        """Start every enabled decoder."""
        for decoder in self.decoders:
            if decoder.config.enabled:
                decoder.start(self.on_frame)

    async def stop(self) -> None:
        """Stop every decoder."""
        await asyncio.gather(*(d.stop() for d in self.decoders))

    async def replace_decoders(self, candidate: list[DecoderSupervisor]) -> None:
        """Switch to ``candidate``'s decoders, restarting only those whose config changed.

        A running decoder whose config equals the candidate's by value stays connected.
        Every other running decoder is stopped before the candidate's new enabled
        decoders start, so a changed decoder releases its link first.

        Args:
            candidate: Supervisors built from the new settings and not started.
        """
        running = {d.name: d for d in self.decoders}
        decoders: list[DecoderSupervisor] = []
        fresh: list[DecoderSupervisor] = []
        for decoder in candidate:
            prior = running.get(decoder.name)
            if prior is not None and prior.config == decoder.config:
                decoders.append(running.pop(decoder.name))
            else:
                decoders.append(decoder)
                fresh.append(decoder)
        for decoder in fresh:
            for callback in self._health_callbacks:
                decoder.on_health(callback)
        await asyncio.gather(*(d.stop() for d in running.values()))
        self.decoders = decoders
        for decoder in fresh:
            if decoder.config.enabled:
                decoder.start(self.on_frame)

    def supervisor(self, name: str) -> DecoderSupervisor:
        """Return the supervisor for a configured decoder.

        Raises:
            KeyError: No decoder has that name.
        """
        for decoder in self.decoders:
            if decoder.name == name:
                return decoder
        known = [d.name for d in self.decoders]
        raise KeyError(f"unknown decoder {name!r}; configured: {known}")

    def statuses(self) -> list[DecoderOut]:
        """Describe every configured decoder; a disabled one reports itself disconnected."""
        return [DecoderOut(config=d.config, health=self.health_of(d)) for d in self.decoders]

    @staticmethod
    def health_of(decoder: DecoderSupervisor) -> DeviceHealth:
        """Return the decoder's health, or a disconnected ``disabled`` one when disabled."""
        if decoder.config.enabled:
            return decoder.health
        return DeviceHealth(state=DeviceState.DISCONNECTED, message="disabled")

    async def recent(self, limit: int = 50, pass_id: int | None = None) -> list[TelemetryRecord]:
        """Return up to ``limit`` stored frames, newest first, optionally of one pass."""
        return await self._store.recent(limit, pass_id=pass_id)

    async def on_frame(self, decoder: str, frame: RawFrame) -> None:
        """Store a frame, filed to the running pass when there is one, and publish it."""
        status = self._track()
        active = status.state in ACTIVE_STATES
        record = await self._store.add(
            frame,
            source=decoder,
            pass_id=status.pass_id if active else None,
            norad_id=status.norad_id if active else None,
        )
        data: dict[str, Any] = record.model_dump(mode="json")
        self._events.publish({"type": "telemetry.frame", "data": data})
