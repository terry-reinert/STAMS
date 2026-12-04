"""Rotator driver for a Yaesu GS-232A or GS-232B controller on a serial port."""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from typing import Literal

import serialx
from pydantic import BaseModel, Field, ValidationInfo, field_validator

from stams.drivers.errors import CommandRejected
from stams.drivers.health import DeviceHealth, DeviceState
from stams.drivers.rotator import AzEl, RotatorCapabilities

_log = logging.getLogger("stams.drivers.gs232")
WRITE_SETTLE_S = 0.05
REPLY_CHUNK_BYTES = 64
DRAIN_TIMEOUT_S = 0.005
VARIANT_B_REPLY = re.compile(rb"AZ=(\d+)\s+EL=(\d+)")
VARIANT_A_REPLY = re.compile(rb"\+0?(\d{3})\+0?(\d{3})")


class Gs232Settings(BaseModel):
    """Settings for :class:`Gs232Rotator`.

    Attributes:
        port: Serial device path or a serialx URL such as ``socket://host:port``.
        baudrate: Serial speed; the link is 8N1.
        variant: ``B`` answers ``C2`` with ``AZ=123 EL=045``; ``A`` with ``+0123+0045``.
        timeout_s: Timeout for each read.
        az_max_deg: Highest azimuth; 450 when the controller has overlap enabled.
        el_max_deg: Highest elevation; 180 for a flip-over capable mount.
        home_az_deg: Azimuth that :meth:`Gs232Rotator.park` moves to, from 0 to
            ``az_max_deg``. It is in the device frame, without calibration offsets.
        home_el_deg: Elevation that :meth:`Gs232Rotator.park` moves to, from 0 to
            ``el_max_deg``. It is in the device frame, without calibration offsets.
    """

    port: str
    baudrate: int = Field(default=9600, gt=0)
    variant: Literal["A", "B"] = "B"
    timeout_s: float = Field(default=0.4, gt=0)
    az_max_deg: Literal[360, 450] = 450
    el_max_deg: Literal[90, 180] = 180
    home_az_deg: int = 0
    home_el_deg: int = 0

    @field_validator("home_az_deg", "home_el_deg")
    @classmethod
    def _home_within_limit(cls, value: int, info: ValidationInfo) -> int:
        limit_field = "az_max_deg" if info.field_name == "home_az_deg" else "el_max_deg"
        limit = info.data.get(limit_field)
        if limit is not None and not 0 <= value <= limit:
            raise ValueError(f"{info.field_name} {value} is outside 0 to {limit_field} {limit}")
        return value


class Gs232Rotator:
    """Az/el rotator driven through the GS-232 serial command set.

    Each command first drains pending input for up to ``DRAIN_TIMEOUT_S`` (5 ms), so a late
    reply to the previous command cannot be misread as the next answer, at the cost of 5 ms
    per command.
    """

    settings_model = Gs232Settings

    def __init__(
        self,
        name: str,
        settings: BaseModel,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        timeout: Callable[[float], AbstractAsyncContextManager[object]] = asyncio.timeout,
    ) -> None:
        """Create the driver; the port is not opened until :meth:`connect`.

        Args:
            name: Device name from the station configuration.
            settings: A :class:`Gs232Settings` instance.
            sleep: Awaitable delay used after each write; tests inject a recorder.
            timeout: Builds the async context manager that bounds each open and reply
                read by ``timeout_s``; tests inject one that expires without waiting.

        Raises:
            TypeError: If ``settings`` is not a :class:`Gs232Settings`.
        """
        if not isinstance(settings, Gs232Settings):
            raise TypeError(f"{name}: expected Gs232Settings, got {type(settings).__name__}")
        self.name = name
        self._settings = settings
        self._sleep = sleep
        self._timeout = timeout
        self.capabilities = RotatorCapabilities(
            az_min_deg=0,
            az_max_deg=settings.az_max_deg,
            el_min_deg=0,
            el_max_deg=settings.el_max_deg,
            resolution_deg=1.0,
            has_park=False,
        )
        self._serial: serialx.AsyncSerial | None = None
        self._health = DeviceHealth(state=DeviceState.DISCONNECTED)

    def _fault(self, error: Exception) -> None:
        self._health = DeviceHealth(state=DeviceState.FAULTED, message=str(error))

    async def _guarded[T](self, call: Callable[[], Awaitable[T]]) -> T:
        try:
            return await call()
        except OSError as error:
            self._fault(error)
            raise
        except serialx.SerialException as error:
            link_error = OSError(f"{self.name}: serial error: {error}")
            self._fault(link_error)
            raise link_error from error

    def _port(self) -> serialx.AsyncSerial:
        if self._serial is None:
            raise ConnectionError(f"{self.name}: serial port is not open")
        return self._serial

    async def _discard_pending_input(self) -> None:
        """Drop unread bytes so a late reply is not taken as the next command's answer."""
        serial = self._port()
        try:
            async with asyncio.timeout(DRAIN_TIMEOUT_S):
                while await serial.read(REPLY_CHUNK_BYTES):
                    pass
        except TimeoutError:
            return

    async def _write(self, command: bytes) -> None:
        await self._discard_pending_input()
        await self._port().write(command)
        await self._sleep(WRITE_SETTLE_S)

    async def _read_position_reply(self) -> bytes:
        try:
            async with self._timeout(self._settings.timeout_s):
                return await self._port().readuntil(b"\n")
        except asyncio.IncompleteReadError as error:
            raise ConnectionError(f"{self.name}: controller closed the link") from error

    async def _read_position(self) -> AzEl:
        await self._write(b"C2\r")
        reply = await self._read_position_reply()
        pattern = VARIANT_B_REPLY if self._settings.variant == "B" else VARIANT_A_REPLY
        match = pattern.search(reply)
        if match is None:
            raise OSError(f"{self.name}: malformed position reply {reply!r}")
        position = AzEl(azimuth_deg=float(match[1]), elevation_deg=float(match[2]))
        value = f"az={position.azimuth_deg:.0f} el={position.elevation_deg:.0f}"
        self._health = self._health.model_copy(update={"last_value": value})
        return position

    async def connect(self) -> None:
        """Open the serial port and issue one ``C2`` to confirm the controller answers."""
        await self._close_quietly()
        self._health = DeviceHealth(state=DeviceState.CONNECTING)
        serial: serialx.AsyncSerial | None = None
        try:
            serial = serialx.async_serial_for_url(
                self._settings.port, baudrate=self._settings.baudrate
            )
            async with self._timeout(self._settings.timeout_s):
                await serial.open()
            self._serial = serial
            await self._read_position()
        except BaseException as error:
            await self._close_quietly()
            await self._close_handle_quietly(serial)
            if isinstance(error, serialx.SerialException):
                link_error = OSError(f"{self.name}: serial error: {error}")
                self._fault(link_error)
                raise link_error from error
            if isinstance(error, OSError):
                self._fault(error)
            raise
        self._health = DeviceHealth(state=DeviceState.CONNECTED, last_value=self._health.last_value)

    async def _close_quietly(self) -> None:
        try:
            await self.close()
        except OSError as error:
            _log.warning("%s: closing the serial port failed: %s", self.name, error)

    async def _close_handle_quietly(self, serial: serialx.AsyncSerial | None) -> None:
        if serial is None:
            return
        try:
            await serial.close()
        except (OSError, serialx.SerialException) as error:
            _log.warning("%s: closing the serial port failed: %s", self.name, error)

    async def close(self) -> None:
        """Close the serial port; safe to call when already closed.

        Raises:
            OSError: If the port reports an error while closing. The driver is still
                disconnected afterwards.
        """
        serial, self._serial = self._serial, None
        try:
            if serial is not None:
                await serial.close()
        except serialx.SerialException as error:
            raise OSError(f"{self.name}: serial error while closing: {error}") from error
        finally:
            self._health = DeviceHealth(state=DeviceState.DISCONNECTED)

    async def get_position(self) -> AzEl:
        """Return the pointing direction reported by the controller."""
        return await self._guarded(self._read_position)

    async def set_position(self, target: AzEl) -> None:
        """Start moving toward ``target`` rounded to whole degrees.

        Raises:
            CommandRejected: If the target is outside the limits, nothing is written, or if
                the controller answers with ``?``.
        """
        caps = self.capabilities
        az = round(target.azimuth_deg)
        el = round(target.elevation_deg)
        if not (0 <= az <= caps.az_max_deg and 0 <= el <= caps.el_max_deg):
            raise CommandRejected(
                f"{self.name}: az={az} el={el} is outside az 0..{caps.az_max_deg:g} "
                f"el 0..{caps.el_max_deg:g}"
            )
        await self._guarded(lambda: self._move(az, el))

    async def _move(self, az: int, el: int) -> None:
        await self._write(f"W{az:03d} {el:03d}\r".encode())
        try:
            async with self._timeout(self._settings.timeout_s):
                reply = await self._port().read(REPLY_CHUNK_BYTES)
        except TimeoutError:
            return
        if not reply:
            raise ConnectionError(f"{self.name}: controller closed the link")
        if b"?" in reply:
            raise CommandRejected(f"{self.name}: controller rejected W{az:03d} {el:03d}")

    async def stop(self) -> None:
        """Halt movement where the rotator currently points."""
        await self._guarded(lambda: self._write(b"S\r"))

    async def park(self) -> AzEl:
        """Move to the configured home position; the controller has no park command.

        Returns:
            The home position.
        """
        home = AzEl(
            azimuth_deg=self._settings.home_az_deg, elevation_deg=self._settings.home_el_deg
        )
        await self.set_position(home)
        return home

    def health(self) -> DeviceHealth:
        """Return the cached connection health."""
        return self._health
