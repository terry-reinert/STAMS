"""Connection lifecycle and read loop for one telemetry decoder."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from pydantic import ValidationError

from stams.config import DecoderConfig
from stams.drivers.health import DeviceHealth, DeviceState
from stams.errors import ConfigError
from stams.telemetry.base import RawFrame, TelemetrySource

_log = logging.getLogger("stams.telemetry")

DEFAULT_BACKOFF_S: tuple[float, ...] = (1, 2, 5, 10, 30)
DEFAULT_CONNECT_TIMEOUT_S = 5.0
RESTART_MARGIN_S = 1.0

FrameCallback = Callable[[str, RawFrame], Awaitable[None]]
HealthCallback = Callable[[str, DeviceHealth], None]


class DecoderSupervisor:
    """Owns one telemetry source: connects it, reads frames, and reconnects after faults."""

    def __init__(
        self,
        config: DecoderConfig,
        source_cls: Any,
        *,
        index: int,
        backoff_s: Sequence[float] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """Create the source from validated settings; nothing is connected yet.

        Args:
            config: The configured decoder.
            source_cls: Source class; its ``settings_model`` validates ``config.settings``.
            index: Position of the decoder in the settings ``decoders`` list, used to name
                the field in a validation error.
            backoff_s: Delays between reconnect attempts, the last repeating; defaults to
                ``DEFAULT_BACKOFF_S`` read at construction.
            sleep: Awaitable sleep, injectable for tests.

        Raises:
            ConfigError: The decoder settings fail validation.
        """
        try:
            settings = source_cls.settings_model.model_validate(config.settings)
        except ValidationError as err:
            raise ConfigError.from_validation(err, prefix=f"decoders[{index}].settings") from err
        self.config = config
        self.source: TelemetrySource = source_cls(config.name, settings)
        self._connect_timeout_s = float(getattr(settings, "timeout_s", DEFAULT_CONNECT_TIMEOUT_S))
        self._backoff_s = tuple(DEFAULT_BACKOFF_S if backoff_s is None else backoff_s)
        self._sleep = sleep
        self._callbacks: list[HealthCallback] = []
        self._task: asyncio.Task[None] | None = None
        self._settled = asyncio.Event()
        self._frames = 0
        self._failures = 0
        self._health = DeviceHealth(state=DeviceState.DISCONNECTED)

    @property
    def name(self) -> str:
        """Configured decoder name."""
        return self.config.name

    @property
    def health(self) -> DeviceHealth:
        """State transitions this supervisor has observed."""
        return self._health

    def on_health(self, callback: HealthCallback) -> None:
        """Register a callback invoked as ``(name, health)`` on every state change."""
        self._callbacks.append(callback)

    def _set_state(
        self, state: DeviceState, message: str = "", *, last_value: str | None = None
    ) -> None:
        if state is self._health.state and state is not DeviceState.FAULTED:
            return
        self._health = DeviceHealth(state=state, message=message, last_value=last_value)
        for callback in self._callbacks:
            try:
                callback(self.name, self._health)
            except Exception:
                _log.exception("%s: health callback failed", self.name)

    def start(self, on_frame: FrameCallback) -> None:
        """Start the connect and read loop; does nothing while it is already running.

        Args:
            on_frame: Awaited as ``(name, frame)`` for every frame read.
        """
        if self._task is not None and not self._task.done():
            return
        self._failures = 0
        self._settled = asyncio.Event()
        self._set_state(DeviceState.CONNECTING)
        self._task = asyncio.create_task(self._run(on_frame))

    async def stop(self) -> None:
        """Cancel the loop, close the source, and mark the decoder disconnected."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            (outcome,) = await asyncio.gather(task, return_exceptions=True)
            if isinstance(outcome, Exception):
                _log.error("%s: decoder loop failed: %r", self.name, outcome)
        await self._close()
        self._set_state(DeviceState.DISCONNECTED)
        self._settled.set()

    async def restart(self, on_frame: FrameCallback) -> None:
        """Stop the decoder, start it again, and wait for its first connect attempt.

        Returns once the attempt has ended connected or faulted, or when the source's
        connect timeout plus a second has passed; a faulted decoder keeps retrying in the
        background. Callers read ``health`` for the outcome.
        """
        await self.stop()
        self.start(on_frame)
        try:
            await asyncio.wait_for(self._settled.wait(), self._connect_timeout_s + RESTART_MARGIN_S)
        except TimeoutError:
            _log.warning("%s: first connect attempt has not settled", self.name)

    async def _close(self) -> None:
        try:
            await self.source.close()
        except Exception:
            _log.exception("%s: close failed", self.name)

    async def _run(self, on_frame: FrameCallback) -> None:
        while True:
            try:
                await self.source.connect()
            except Exception as err:
                self._set_state(DeviceState.FAULTED, str(err) or type(err).__name__)
                self._settled.set()
            else:
                self._set_state(DeviceState.CONNECTED, last_value=self._last_value())
                self._settled.set()
                await self._read_until_fault(on_frame)
            await self._back_off()

    async def _read_until_fault(self, on_frame: FrameCallback) -> None:
        try:
            await self._read_forever(on_frame)
        except Exception as err:
            if not isinstance(err, ConnectionError | OSError):
                _log.exception("%s: reading failed", self.name)
            self._set_state(DeviceState.FAULTED, str(err) or type(err).__name__)
            await self._close()

    async def _back_off(self) -> None:
        """Wait the next backoff delay; a frame read since the last wait restarted the delays."""
        delay = self._backoff_s[min(self._failures, len(self._backoff_s) - 1)]
        self._failures += 1
        await self._sleep(delay)
        self._set_state(DeviceState.CONNECTING)

    def _last_value(self) -> str | None:
        parts = [f"{self._frames} frames"] if self._frames else []
        reported = self.source.health().last_value
        if reported:
            parts.append(reported)
        return ", ".join(parts) or None

    async def _read_forever(self, on_frame: FrameCallback) -> None:
        while True:
            frame = await self.source.read()
            self._frames += 1
            self._failures = 0
            self._health = self._health.model_copy(update={"last_value": self._last_value()})
            try:
                await on_frame(self.name, frame)
            except Exception:
                _log.exception("%s: handling a frame failed", self.name)
