"""Connection lifecycle, serialized access, and reconnect for one device."""

import asyncio
import itertools
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from pydantic import ValidationError

from stams.config import DeviceConfig
from stams.drivers.errors import CommandRejected, CommandUnsupported
from stams.drivers.health import DeviceHealth, DeviceState
from stams.drivers.radio import Radio
from stams.drivers.rotator import Rotator
from stams.errors import ConfigError

_log = logging.getLogger("stams.station")

HealthCallback = Callable[[str, DeviceHealth], None]


class DeviceUnavailable(RuntimeError):  # noqa: N818 - name fixed by the station interface
    """The device is not connected, so the call was not attempted."""


class DeviceSupervisor:
    """Owns one driver: connects it, serializes calls, and reconnects after faults."""

    _connection_numbers = itertools.count(1)

    def __init__(
        self,
        config: DeviceConfig,
        driver_cls: Any,
        *,
        index: int,
        backoff_s: Sequence[float] = (1, 2, 5, 10, 30),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """Create the driver from validated settings; nothing is connected yet.

        Args:
            config: The configured device.
            driver_cls: Driver class; its ``settings_model`` validates ``config.settings``.
            index: Position of the device in the settings ``devices`` list, used to name
                the field in a validation error.
            backoff_s: Delays between reconnect attempts; the last value repeats.
            sleep: Awaitable sleep, injectable for tests.

        Raises:
            ConfigError: The device settings fail validation.
        """
        try:
            settings = driver_cls.settings_model.model_validate(config.settings)
        except ValidationError as err:
            raise ConfigError.from_validation(err, prefix=f"devices[{index}].settings") from err
        self.config = config
        self.device: Radio | Rotator = driver_cls(config.name, settings)
        self._backoff_s = tuple(backoff_s)
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._callbacks: list[HealthCallback] = []
        self._reconnect_task: asyncio.Task[None] | None = None
        self._stopped = False
        self._health = DeviceHealth(state=DeviceState.DISCONNECTED)
        self._connection = 0

    @property
    def name(self) -> str:
        """Configured device name."""
        return self.config.name

    @property
    def health(self) -> DeviceHealth:
        """State transitions this supervisor has observed."""
        return self._health

    @property
    def connection(self) -> int:
        """Number of the current or most recent connection, 0 before the first.

        Every successful connect, including each reconnect after a fault, takes a new
        number larger than any taken before by any supervisor, so a change means the
        device may have lost whatever state was set on it.
        """
        return self._connection

    def on_health(self, callback: HealthCallback) -> None:
        """Register a callback invoked as ``(name, health)`` on every state change."""
        self._callbacks.append(callback)

    def _set_state(self, state: DeviceState, message: str = "") -> None:
        self._health = DeviceHealth(state=state, message=message)
        for callback in self._callbacks:
            try:
                callback(self.name, self._health)
            except Exception:
                _log.exception("%s: health callback failed", self.name)

    async def start(self) -> None:
        """Connect the device; on failure mark it faulted and keep retrying."""
        self._stopped = False
        self._set_state(DeviceState.CONNECTING)
        try:
            await self.device.connect()
        except Exception as err:
            self._set_state(DeviceState.FAULTED, str(err))
            self._schedule_reconnect()
            return
        self._connected()

    def _connected(self) -> None:
        self._connection = next(DeviceSupervisor._connection_numbers)
        self._set_state(DeviceState.CONNECTED)

    async def stop(self) -> None:
        """Cancel reconnecting, wait for any in-flight call, and close the device."""
        self._stopped = True
        task, self._reconnect_task = self._reconnect_task, None
        if task is not None:
            task.cancel()
            (outcome,) = await asyncio.gather(task, return_exceptions=True)
            if isinstance(outcome, Exception):
                _log.error("%s: reconnect task failed: %r", self.name, outcome)
        async with self._lock:
            try:
                if self._health.state is DeviceState.CONNECTED:
                    await self.device.close()
            except Exception:
                _log.exception("%s: close failed during stop", self.name)
            finally:
                self._set_state(DeviceState.DISCONNECTED)

    async def call[T](self, fn: Callable[[Any], Awaitable[T]]) -> T:
        """Run ``fn(device)`` exclusively, faulting the device if the link fails.

        A refused command (``CommandRejected``) is re-raised and leaves the device
        connected. A ``NotImplementedError`` from the driver is re-raised as
        ``CommandUnsupported``, a ``CommandRejected``, and also leaves the device
        connected. Any other exception marks the device faulted, closes it, and starts
        reconnecting before it is re-raised.

        Args:
            fn: Coroutine function taking the driver.

        Returns:
            Whatever ``fn`` returns.

        Raises:
            DeviceUnavailable: The device is not connected; the driver is not touched.
            CommandUnsupported: The device does not support the command.
            CommandRejected: The device refused the input.
        """
        async with self._lock:
            state = self._health.state
            if state is not DeviceState.CONNECTED:
                raise DeviceUnavailable(f"{self.name}: device is {state.value}")
            try:
                return await fn(self.device)
            except CommandRejected:
                raise
            except NotImplementedError as err:
                raise CommandUnsupported(f"{self.name}: not supported") from err
            except Exception as err:
                self._set_state(DeviceState.FAULTED, str(err))
                await self._close_after_fault()
                self._schedule_reconnect()
                raise

    async def fault(self, reason: str) -> None:
        """Mark a connected device faulted, close it, and start reconnecting.

        Uses the same path as a failed call. Does nothing when the device is not connected.

        Args:
            reason: Message recorded in the device health.
        """
        async with self._lock:
            if self._health.state is not DeviceState.CONNECTED:
                return
            self._set_state(DeviceState.FAULTED, reason)
            await self._close_after_fault()
            self._schedule_reconnect()

    async def _close_after_fault(self) -> None:
        try:
            await self.device.close()
        except Exception:
            _log.exception("%s: close after fault failed", self.name)

    def _schedule_reconnect(self) -> None:
        if self._stopped:
            return
        if self._reconnect_task is None or self._reconnect_task.done():
            self._reconnect_task = asyncio.create_task(self._reconnect())

    async def _reconnect(self) -> None:
        attempt = 0
        while True:
            delay = self._backoff_s[min(attempt, len(self._backoff_s) - 1)]
            attempt += 1
            await self._sleep(delay)
            if self._stopped:
                return
            self._set_state(DeviceState.CONNECTING)
            try:
                await self.device.connect()
            except Exception as err:
                self._set_state(DeviceState.FAULTED, str(err))
                continue
            self._connected()
            return
