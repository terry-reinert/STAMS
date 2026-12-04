"""Radio driver for Icom transceivers over CI-V on a serial port."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

import serialx
from pydantic import BaseModel, Field

from stams.drivers.civ import (
    CONTROLLER,
    MODE_BYTES,
    NG,
    OK,
    Frame,
    build_frame,
    decode_frequency,
    encode_frequency,
    mode_from_byte,
    parse_frames,
)
from stams.drivers.errors import CommandRejected
from stams.drivers.health import DeviceHealth, DeviceState
from stams.drivers.radio import FrequencyRange, Mode, RadioCapabilities, Role, RoleAssignment, Vfo

_log = logging.getLogger("stams.drivers.icom_civ")
REPLY_CHUNK_BYTES = 64
DRAIN_TIMEOUT_S = 0.005
SUB_DRIFT_HZ = 1000
CTCSS_TENTHS = (670, 2541)

_SELECT = 0x07
_READ_FREQUENCY = b"\x03"
_READ_MODE = b"\x04"
_SET_FREQUENCY = b"\x05"
_SET_MODE = b"\x06"
_READ_ID = b"\x19\x00"
_SAT_MODE = b"\x16\x5a"
_DATA_MODE = b"\x1a\x06"
_SET_TONE = b"\x1b\x00"
_PTT = b"\x1c\x00"
_TONE_ENCODER = b"\x16\x42"

_MAIN, _SUB, _VFO_A, _VFO_B = 0xD0, 0xD1, 0x00, 0x01
_SIDE_NAMES = {_MAIN: "main", _SUB: "sub", _VFO_A: "a", _VFO_B: "b"}
_HF_MHZ = ((1.8, 54.0),)
_GENERIC_MHZ = ((0.1, 60.0),)
_A_B_SELECT = {Vfo.A: _VFO_A, Vfo.B: _VFO_B, Vfo.MAIN: _VFO_A, Vfo.CURRENT: _VFO_A, Vfo.SUB: _VFO_B}


class CivModel(StrEnum):
    """Which Icom radio is on the bus, and so the commands and coverage used."""

    IC9100 = "ic9100"
    IC7410 = "ic7410"
    GENERIC = "generic"


@dataclass(frozen=True)
class _Profile:
    default_address: int
    full_duplex: bool
    sat_mode: bool
    data_flag: bool
    coverage_mhz: tuple[tuple[float, float], ...]
    select: dict[Vfo, int]
    modes: tuple[Mode, ...] = tuple(Mode)
    subtone: bool = True


_PROFILES = {
    CivModel.IC9100: _Profile(
        default_address=0x7C,
        full_duplex=True,
        sat_mode=True,
        data_flag=True,
        coverage_mhz=(*_HF_MHZ, (144.0, 148.0), (430.0, 450.0)),
        select={Vfo.MAIN: _MAIN, Vfo.SUB: _SUB, Vfo.A: _MAIN, Vfo.B: _MAIN, Vfo.CURRENT: _MAIN},
    ),
    CivModel.IC7410: _Profile(
        default_address=0x80,
        full_duplex=False,
        sat_mode=False,
        data_flag=True,
        coverage_mhz=_HF_MHZ,
        select=_A_B_SELECT,
    ),
    CivModel.GENERIC: _Profile(
        default_address=0x7C,
        full_duplex=False,
        sat_mode=False,
        data_flag=False,
        coverage_mhz=_GENERIC_MHZ,
        select=_A_B_SELECT,
        modes=tuple(mode for mode in Mode if mode is not Mode.DATA),
        subtone=False,
    ),
}


class IcomCivSettings(BaseModel):
    """Settings for :class:`IcomCivRadio`.

    Attributes:
        port: Serial device path or a serialx URL such as ``socket://host:port``.
        baudrate: Serial speed; the link is 8N1 and must match the radio's CI-V baud rate.
        model: Radio model, which sets coverage, VFO names, and satellite mode.
        address: The radio's CI-V address; unset means 0x7C for ``ic9100`` and
            ``generic``, 0x80 for ``ic7410``.
        timeout_s: Time allowed for each reply.
        filter: IF filter, 1 to 3, sent with every mode change.
    """

    port: str
    baudrate: int = Field(default=19200, gt=0)
    model: CivModel = CivModel.IC9100
    address: int | None = Field(default=None, ge=0x01, le=0xDF)
    timeout_s: float = Field(default=0.5, gt=0)
    filter: Literal[1, 2, 3] = 1

    @property
    def resolved_address(self) -> int:
        """Return ``address``, or the model's default address when it is unset."""
        if self.address is not None:
            return self.address
        return _PROFILES[self.model].default_address


def _describe(frame: bytes) -> str:
    return frame.hex(" ").upper()


class IcomCivRadio:
    """Icom transceiver driven through CI-V frames on a serial port.

    Each command first drains pending input for up to ``DRAIN_TIMEOUT_S`` (5 ms), then
    reads until the radio's reply arrives. Every command on a VFO selects it with ``07``
    first, so a band chosen at the front panel never redirects a write.
    """

    settings_model = IcomCivSettings

    def __init__(
        self,
        name: str,
        settings: BaseModel,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Create the driver; the port is not opened until :meth:`connect`.

        Args:
            name: Device name from the station configuration.
            settings: An :class:`IcomCivSettings` instance.
            clock: Monotonic time source in seconds, read for each reply deadline.

        Raises:
            TypeError: If ``settings`` is not an :class:`IcomCivSettings`.
        """
        if not isinstance(settings, IcomCivSettings):
            raise TypeError(f"{name}: expected IcomCivSettings, got {type(settings).__name__}")
        self.name = name
        self._settings = settings
        self._clock = clock
        self._address = settings.resolved_address
        self._model = settings.model
        self._profile = _PROFILES[settings.model]
        self._ranges = [
            FrequencyRange(low_hz=round(low * 1e6), high_hz=round(high * 1e6))
            for low, high in self._profile.coverage_mhz
        ]
        self.capabilities = RadioCapabilities(
            full_duplex=self._profile.full_duplex,
            sat_mode=self._profile.sat_mode,
            ptt=True,
            vfo_readback=True,
            subtone=self._profile.subtone,
            recording=False,
            modes=list(self._profile.modes),
            min_step_hz=1,
            coverage={role: list(self._ranges) for role in (Role.UPLINK, Role.DOWNLINK)},
        )
        self._serial: serialx.AsyncSerial | None = None
        self._frequencies: dict[str, int] = {}
        self._sub_set_hz: int | None = None
        self._uplink_vfo = Vfo.CURRENT
        self._warned_sub = False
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

    def _is_reply(self, frame: Frame, cmd: int) -> bool:
        if frame.to != CONTROLLER or frame.sender != self._address:
            _log.debug(
                "%s: skipping frame to 0x%02X from 0x%02X", self.name, frame.to, frame.sender
            )
            return False
        if frame.cmd in (OK, NG, cmd):
            return True
        _log.debug("%s: skipping reply to command 0x%02X", self.name, frame.cmd)
        return False

    async def _read_reply(self, request: bytes, cmd: int) -> Frame:
        buffer = b""
        deadline = self._clock() + self._settings.timeout_s
        try:
            while True:
                remaining = deadline - self._clock()
                if remaining <= 0:
                    raise TimeoutError
                async with asyncio.timeout(remaining):
                    chunk = await self._port().read(REPLY_CHUNK_BYTES)
                if not chunk:
                    raise ConnectionError(f"{self.name}: radio closed the link")
                frames, buffer = parse_frames(buffer + chunk)
                reply = next((f for f in frames if self._is_reply(f, cmd)), None)
                if reply is not None:
                    return reply
        except TimeoutError as error:
            raise TimeoutError(
                f"{self.name}: no reply to {_describe(request)} within "
                f"{self._settings.timeout_s:g} s"
            ) from error

    async def _send(self, command: bytes, data: bytes = b"") -> Frame:
        """Write one command and return the radio's reply.

        Raises:
            CommandRejected: If the radio answers ``FA`` (NG).
        """
        request = build_frame(self._address, command, data)
        await self._discard_pending_input()
        await self._port().write(request)
        reply = await self._read_reply(request, command[0])
        if reply.cmd == NG:
            raise CommandRejected(f"{self.name}: radio refused {_describe(request)}")
        return reply

    async def _query(self, command: bytes) -> Frame:
        reply = await self._send(command)
        if reply.cmd != command[0]:
            raise OSError(f"{self.name}: malformed reply to {command.hex().upper()}: {reply}")
        return reply

    async def _select(self, side: int) -> None:
        await self._send(bytes((_SELECT, side)))

    async def _on_vfo[T](self, vfo: Vfo, call: Callable[[], Awaitable[T]]) -> T:
        """Select ``vfo``, run ``call``, and after SUB select MAIN again.

        MAIN stays selected so the radio's dial keeps tuning MAIN between commands.
        """
        side = self._profile.select[vfo]
        await self._select(side)
        if side != _SUB:
            return await call()
        try:
            result = await call()
        except CommandRejected:
            await self._select(_MAIN)
            raise
        await self._select(_MAIN)
        return result

    async def _check_id(self) -> None:
        reply = await self._query(_READ_ID)
        if reply.data != bytes((0x00, self._address)):
            reported = f"0x{reply.data[-1]:02X}" if reply.data else "nothing"
            raise OSError(
                f"{self.name}: radio reports CI-V address {reported}, but the configured "
                f"address is 0x{self._address:02X}"
            )

    async def connect(self) -> None:
        """Open the serial port and read the radio's ID (``19 00``) to confirm its address.

        Raises:
            OSError: If the port cannot be opened, or the ID reply does not carry the
                configured address.
            TimeoutError: If the radio does not answer within ``timeout_s``.
        """
        await self._close_quietly()
        self._health = DeviceHealth(state=DeviceState.CONNECTING)
        self._frequencies = {}
        self._sub_set_hz = None
        self._warned_sub = False
        serial: serialx.AsyncSerial | None = None
        try:
            serial = serialx.async_serial_for_url(
                self._settings.port, baudrate=self._settings.baudrate
            )
            async with asyncio.timeout(self._settings.timeout_s):
                await serial.open()
            self._serial = serial
            await self._check_id()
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
        self._health = DeviceHealth(state=DeviceState.CONNECTED)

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

    def _remember(self, vfo: Vfo, hz: int) -> None:
        self._frequencies[_SIDE_NAMES[self._profile.select[vfo]]] = hz
        value = " ".join(
            f"{side}={self._frequencies[side]}"
            for side in _SIDE_NAMES.values()
            if side in self._frequencies
        )
        self._health = self._health.model_copy(update={"last_value": value})

    def _check_sub_drift(self, vfo: Vfo, hz: int) -> None:
        if self._profile.select[vfo] != _SUB or self._sub_set_hz is None or self._warned_sub:
            return
        if abs(hz - self._sub_set_hz) > SUB_DRIFT_HZ:
            self._warned_sub = True
            _log.warning(
                "%s: SUB reads %d Hz but STAMS last set %d Hz; turn off the radio's MAIN/SUB "
                "tracking, or it moves SUB whenever MAIN is tuned",
                self.name,
                hz,
                self._sub_set_hz,
            )

    async def get_frequency(self, vfo: Vfo) -> int:
        """Return the VFO frequency in hertz.

        Raises:
            OSError: If the reply carries no readable frequency.
        """

        async def read() -> int:
            reply = await self._on_vfo(vfo, lambda: self._query(_READ_FREQUENCY))
            try:
                return decode_frequency(reply.data)
            except ValueError as error:
                raise OSError(f"{self.name}: malformed frequency reply: {error}") from error

        hz = await self._guarded(read)
        self._remember(vfo, hz)
        self._check_sub_drift(vfo, hz)
        return hz

    async def set_frequency(self, vfo: Vfo, hz: int) -> None:
        """Tune the VFO to ``hz``.

        Raises:
            CommandRejected: If ``hz`` is outside the model's coverage, nothing is written;
                or if the radio answers NG.
        """
        if not any(r.low_hz <= hz <= r.high_hz for r in self._ranges):
            coverage = [(r.low_hz, r.high_hz) for r in self._ranges]
            raise CommandRejected(
                f"{self.name}: {vfo.name} frequency {hz} Hz is outside coverage {coverage}"
            )
        data = encode_frequency(hz)
        await self._guarded(lambda: self._on_vfo(vfo, lambda: self._send(_SET_FREQUENCY, data)))
        self._remember(vfo, hz)
        if self._profile.select[vfo] == _SUB:
            self._sub_set_hz = hz

    async def get_mode(self, vfo: Vfo) -> Mode:
        """Return the VFO operating mode; a data mode reads as USB.

        A mode STAMS has no name for, such as RTTY or DV, raises ``CommandRejected`` on
        purpose: the radio answered correctly, so the device stays connected instead of
        faulting.

        Raises:
            CommandRejected: If the reported mode has no STAMS equivalent.
            OSError: If the reply carries no mode byte.
        """

        async def read() -> int:
            reply = await self._on_vfo(vfo, lambda: self._query(_READ_MODE))
            if not reply.data:
                raise OSError(f"{self.name}: malformed mode reply: {reply}")
            return reply.data[0]

        value = await self._guarded(read)
        mode = mode_from_byte(value)
        if mode is None:
            raise CommandRejected(f"{self.name}: unknown mode byte 0x{value:02X} reported")
        return mode

    async def set_mode(self, vfo: Vfo, mode: Mode) -> None:
        """Set the VFO mode with the configured filter, and the data flag where it exists.

        Raises:
            CommandRejected: If the model does not offer ``mode``; nothing is written.
        """
        if mode not in self._profile.modes:
            raise CommandRejected(
                f"{self.name}: mode {mode.name} is not supported by the {self._model} model"
            )

        async def write() -> None:
            await self._send(_SET_MODE, bytes((MODE_BYTES[mode], self._settings.filter)))
            if self._profile.data_flag:
                await self._send(_DATA_MODE, b"\x01" if mode is Mode.DATA else b"\x00")

        await self._guarded(lambda: self._on_vfo(vfo, write))

    async def set_ptt(self, on: bool) -> None:
        """Key or unkey the transmitter."""
        await self._guarded(lambda: self._send(_PTT, b"\x01" if on else b"\x00"))

    async def set_recording(self, on: bool) -> None:
        """Refuse: a CI-V radio has no recorder.

        Raises:
            NotImplementedError: Always.
        """
        raise NotImplementedError(f"{self.name}: recording not supported")

    async def set_subtone(self, hz: float | None) -> None:
        """Set the CTCSS tone on the uplink band and switch the tone encoder on.

        The uplink band is the one :meth:`configure` was last given: SUB when the radio
        holds both roles, else the VFO of its one role, and the current VFO before any
        assignment. ``hz`` sends ``1B 00`` with the tone then ``16 42 01``; ``None`` sends
        ``16 42 00``, switching the encoder off.

        Raises:
            NotImplementedError: If the model has no subtone, as for ``generic``.
            CommandRejected: If ``hz`` is outside 67.0 to 254.1 Hz; nothing is written.
        """
        if not self._profile.subtone:
            raise NotImplementedError(f"{self.name}: subtone not supported by {self._model}")
        if hz is None:
            await self._guarded(lambda: self._on_vfo(self._uplink_vfo, self._tone_off))
            return
        tenths = round(hz * 10)
        low, high = CTCSS_TENTHS
        if not low <= tenths <= high:
            raise CommandRejected(f"{self.name}: {hz} Hz is outside CTCSS 67.0 to 254.1 Hz")
        data = bytes.fromhex(f"{tenths:06d}")

        async def tone_on() -> None:
            await self._send(_SET_TONE, data)
            await self._send(_TONE_ENCODER, b"\x01")

        await self._guarded(lambda: self._on_vfo(self._uplink_vfo, tone_on))

    async def _tone_off(self) -> None:
        await self._send(_TONE_ENCODER, b"\x00")

    async def configure(self, assignment: RoleAssignment) -> None:
        """Turn satellite mode on when the radio holds both roles, and off for one.

        Also records the uplink band :meth:`set_subtone` uses: SUB for both roles, else
        the VFO of the one role. The band is recorded on every model. A model without
        satellite mode sends nothing.
        """
        both = {Role.UPLINK, Role.DOWNLINK} <= set(assignment.roles)
        if both:
            self._uplink_vfo = Vfo.SUB
        else:
            self._uplink_vfo = next(iter(assignment.vfos.values()), Vfo.CURRENT)
        if not self._profile.sat_mode:
            return
        await self._guarded(lambda: self._send(_SAT_MODE, b"\x01" if both else b"\x00"))

    def health(self) -> DeviceHealth:
        """Return the cached connection health."""
        return self._health
