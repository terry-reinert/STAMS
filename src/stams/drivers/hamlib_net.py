"""Radio driver for a Hamlib rigctld daemon or an application that emulates one."""

import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel, Field

from stams.drivers.errors import CommandRejected
from stams.drivers.hamlib_client import HamlibClient
from stams.drivers.health import DeviceHealth, DeviceState
from stams.drivers.radio import FrequencyRange, Mode, RadioCapabilities, Role, RoleAssignment, Vfo

_LOG = logging.getLogger("stams.drivers")

_DEFAULT_PORT = 4532
_GQRX_PORT = 7356

_VFO_TOKENS = {
    Vfo.MAIN: "Main",
    Vfo.SUB: "Sub",
    Vfo.A: "VFOA",
    Vfo.B: "VFOB",
    Vfo.CURRENT: "currVFO",
}
_WIRE_MODES = {
    Mode.LSB: "LSB",
    Mode.USB: "USB",
    Mode.CW: "CW",
    Mode.CWR: "CWR",
    Mode.FM: "FM",
    Mode.AM: "AM",
    Mode.DATA: "PKTUSB",
}
_MODES_FROM_WIRE: dict[str, Mode | None] = {name: mode for mode, name in _WIRE_MODES.items()} | {
    "PKTLSB": Mode.DATA,
    "PKTFM": Mode.DATA,
}
_SDRPP_MODES_FROM_WIRE = _MODES_FROM_WIRE | {"WFM": Mode.FM, "DSB": None, "RAW": None}
_GQRX_MODES_FROM_WIRE = _MODES_FROM_WIRE | {
    "WFM": Mode.FM,
    "WFM_ST": Mode.FM,
    "AMS": Mode.AM,
    "CWL": Mode.CWR,
    "CWU": Mode.CW,
    "RAW": None,
}
_PASSBANDS_HZ = {
    Mode.LSB: 2400,
    Mode.USB: 2400,
    Mode.CW: 500,
    Mode.CWR: 500,
    Mode.FM: 15000,
    Mode.AM: 6000,
    Mode.DATA: 3000,
}
_SUB_VFOS = frozenset({Vfo.SUB, Vfo.B})


class HamlibProfile(StrEnum):
    """Which program answers on the socket, and so which commands it understands."""

    HAMLIB = "hamlib"
    SDRPP = "sdrpp"
    GQRX = "gqrx"
    SDROXIDE = "sdroxide"


@dataclass(frozen=True)
class _ProfileTraits:
    """What a profile offers; ``extended`` means the ``+`` protocol with VFO selection."""

    roles: tuple[Role, ...]
    ptt: bool
    sat_mode: bool
    subtone: bool
    recording: bool
    extended: bool
    modes: tuple[Mode, ...]
    modes_from_wire: dict[str, Mode | None]


_RECEIVER_MODES = (Mode.FM, Mode.AM, Mode.USB, Mode.LSB, Mode.CW)
_PROFILES = {
    HamlibProfile.HAMLIB: _ProfileTraits(
        roles=(Role.UPLINK, Role.DOWNLINK),
        ptt=True,
        sat_mode=True,
        subtone=True,
        recording=False,
        extended=True,
        modes=tuple(Mode),
        modes_from_wire=_MODES_FROM_WIRE,
    ),
    HamlibProfile.SDRPP: _ProfileTraits(
        roles=(Role.DOWNLINK,),
        ptt=False,
        sat_mode=False,
        subtone=False,
        recording=True,
        extended=False,
        modes=_RECEIVER_MODES,
        modes_from_wire=_SDRPP_MODES_FROM_WIRE,
    ),
    HamlibProfile.GQRX: _ProfileTraits(
        roles=(Role.DOWNLINK,),
        ptt=False,
        sat_mode=False,
        subtone=False,
        recording=True,
        extended=False,
        modes=_RECEIVER_MODES,
        modes_from_wire=_GQRX_MODES_FROM_WIRE,
    ),
    HamlibProfile.SDROXIDE: _ProfileTraits(
        roles=(Role.UPLINK, Role.DOWNLINK),
        ptt=True,
        sat_mode=False,
        subtone=False,
        recording=False,
        extended=True,
        modes=tuple(Mode),
        modes_from_wire=_MODES_FROM_WIRE,
    ),
}


class HamlibNetSettings(BaseModel):
    """Settings for :class:`HamlibNetRadio`.

    Attributes:
        host: Host running the daemon or the application.
        port: TCP port; unset means 7356 for the ``gqrx`` profile and 4532 otherwise.
        timeout_s: Timeout for each connect and each request.
        profile: Program answering on the socket, which sets the commands sent.
        full_duplex: Whether the radio transmits and receives at once.
        coverage_mhz: Tunable ``(low, high)`` ranges in megahertz.
    """

    host: str = "127.0.0.1"
    port: int | None = Field(default=None, ge=1, le=65535)
    timeout_s: float = Field(default=2.0, gt=0)
    profile: HamlibProfile = HamlibProfile.HAMLIB
    full_duplex: bool = False
    coverage_mhz: list[tuple[float, float]] = [(0.1, 6000.0)]

    @property
    def resolved_port(self) -> int:
        """Return ``port``, or the profile's default port when it is unset."""
        if self.port is not None:
            return self.port
        return _GQRX_PORT if self.profile is HamlibProfile.GQRX else _DEFAULT_PORT


class HamlibNetRadio:
    """Radio or SDR application reached over the rigctld text protocol."""

    settings_model = HamlibNetSettings

    def __init__(self, name: str, settings: BaseModel) -> None:
        """Create the driver; nothing is contacted until :meth:`connect`.

        Args:
            name: Device name from the station configuration.
            settings: A :class:`HamlibNetSettings` instance.

        Raises:
            TypeError: If ``settings`` is not a :class:`HamlibNetSettings`.
        """
        if not isinstance(settings, HamlibNetSettings):
            raise TypeError(f"{name}: expected HamlibNetSettings, got {type(settings).__name__}")
        self.name = name
        self._profile_name = settings.profile
        self._profile = _PROFILES[settings.profile]
        self._ranges = [
            FrequencyRange(low_hz=round(low * 1e6), high_hz=round(high * 1e6))
            for low, high in settings.coverage_mhz
        ]
        self.capabilities = RadioCapabilities(
            full_duplex=settings.full_duplex,
            sat_mode=self._profile.sat_mode,
            ptt=self._profile.ptt,
            vfo_readback=True,
            subtone=self._profile.subtone,
            recording=self._profile.recording,
            modes=list(self._profile.modes),
            min_step_hz=1,
            coverage={role: list(self._ranges) for role in self._profile.roles},
        )
        self._client = HamlibClient(name, settings.host, settings.resolved_port, settings.timeout_s)
        self._use_tokens = False
        self._frequencies: dict[str, int] = {}
        self._selected = "main"
        self._uplink_vfo = Vfo.CURRENT
        self._health = DeviceHealth(state=DeviceState.DISCONNECTED)

    def _fault(self, error: Exception) -> None:
        self._health = DeviceHealth(state=DeviceState.FAULTED, message=str(error))

    async def _guarded[T](self, call: Callable[[], Awaitable[T]]) -> T:
        try:
            return await call()
        except OSError as error:
            self._fault(error)
            raise

    async def _request(self, vfo: Vfo, command: str, args: str = "") -> dict[str, str]:
        """Send one command on ``vfo``, naming it or selecting it first.

        Without VFO names, a command on SUB is followed by ``V Main``, even when the
        command is refused, so the radio's dial keeps tuning MAIN between commands.
        """
        if self._use_tokens:
            token = _VFO_TOKENS[vfo]
            return await self._client.request(" ".join(filter(None, (command, token, args))))
        line = " ".join(filter(None, (command, args)))
        if not self._profile.extended or vfo is Vfo.CURRENT:
            return await self._client.request(line)
        await self._select(vfo)
        if vfo is not Vfo.SUB:
            return await self._client.request(line)
        try:
            reply = await self._client.request(line)
        except CommandRejected, NotImplementedError:
            await self._select(Vfo.MAIN)
            raise
        await self._select(Vfo.MAIN)
        return reply

    async def _select(self, vfo: Vfo) -> None:
        await self._client.request(f"V {_VFO_TOKENS[vfo]}")
        self._selected = self._side(vfo)

    def _side(self, vfo: Vfo) -> str:
        if not self._profile.extended:
            return "main"
        if vfo is Vfo.CURRENT:
            return self._selected
        return "sub" if vfo in _SUB_VFOS else "main"

    def _remember(self, vfo: Vfo, hz: int) -> None:
        self._frequencies[self._side(vfo)] = hz
        value = " ".join(
            f"{key}={self._frequencies[key]}" for key in ("main", "sub") if key in self._frequencies
        )
        self._health = self._health.model_copy(update={"last_value": value})

    async def _probe_vfo_mode(self) -> bool:
        try:
            lines = await self._client.request_lines("\\chk_vfo", 1)
        except (NotImplementedError, CommandRejected) as error:
            _LOG.debug("%s: chk_vfo not answered, sending no VFO names: %s", self.name, error)
            return False
        words = lines[0].split() if lines else []
        value = words[-1] if words else None
        if value not in ("0", "1"):
            raise OSError(f"{self.name}: malformed chk_vfo reply {lines!r}")
        return value == "1"

    async def _set(self, vfo: Vfo, command: str, args: str) -> None:
        if self._profile.extended:
            await self._request(vfo, command, args)
            return
        lines = await self._client.request_lines(f"{command} {args}", 1)
        if lines:
            raise OSError(f"{self.name}: unexpected reply {lines!r} to {command}")

    async def _get(self, vfo: Vfo, command: str, keys: tuple[str, ...]) -> list[str]:
        if self._profile.extended:
            reply = await self._request(vfo, command)
            values: list[str] = []
            for key in keys:
                if key not in reply:
                    break
                values.append(reply[key])
            return values
        return await self._client.request_lines(command, len(keys))

    async def connect(self) -> None:
        r"""Open the connection and, on extended profiles, ask whether commands name a VFO.

        The ``hamlib`` and ``sdroxide`` profiles send a plain ``\chk_vfo``, whose one-line
        reply ends in ``0`` or ``1``; a refusal counts as ``0``, and only a link fault or a
        malformed line fails the connection. The ``sdrpp`` and ``gqrx`` profiles send
        nothing. The ``sdroxide`` profile logs a warning that the application's own satellite
        tracking lock must be off, since it would fight the tuning sent here.
        """
        self._health = DeviceHealth(state=DeviceState.CONNECTING)
        self._frequencies = {}
        self._use_tokens = False
        self._selected = "main"
        try:
            await self._client.connect()
            if self._profile.extended:
                self._use_tokens = await self._probe_vfo_mode()
        except Exception as error:
            await self._client.close()
            self._fault(error)
            raise
        if self._profile_name is HamlibProfile.SDROXIDE:
            _LOG.warning(
                "%s: turn off SDRoxide's own satellite tracking lock, or it will retune "
                "against the Doppler correction sent here",
                self.name,
            )
        self._health = DeviceHealth(state=DeviceState.CONNECTED)

    async def close(self) -> None:
        """Close the connection."""
        await self._client.close()
        self._health = DeviceHealth(state=DeviceState.DISCONNECTED)

    async def get_frequency(self, vfo: Vfo) -> int:
        """Return the VFO frequency in hertz.

        Raises:
            OSError: If the reply carries no readable frequency.
        """

        async def read() -> int:
            values = await self._get(vfo, "f", ("Frequency",))
            try:
                hz = round(float(values[0]))
            except (IndexError, ValueError) as error:
                raise OSError(f"{self.name}: malformed frequency reply {values!r}") from error
            self._remember(vfo, hz)
            return hz

        return await self._guarded(read)

    async def set_frequency(self, vfo: Vfo, hz: int) -> None:
        """Tune the VFO to ``hz``.

        Raises:
            CommandRejected: If ``hz`` is outside ``coverage_mhz``; nothing is sent.
        """
        if not any(r.low_hz <= hz <= r.high_hz for r in self._ranges):
            coverage = [(r.low_hz, r.high_hz) for r in self._ranges]
            raise CommandRejected(
                f"{self.name}: {vfo.name} frequency {hz} Hz is outside coverage {coverage}"
            )
        await self._guarded(lambda: self._set(vfo, "F", str(hz)))
        self._remember(vfo, hz)

    async def get_mode(self, vfo: Vfo) -> Mode | None:
        """Return the VFO operating mode, or ``None`` for a mode STAMS has no counterpart for.

        Raises:
            CommandRejected: If the reported mode name is not one the profile knows.
            OSError: If the reply carries no mode.
        """

        async def read() -> str:
            values = await self._get(vfo, "m", ("Mode", "Passband"))
            if not values:
                raise OSError(f"{self.name}: malformed mode reply {values!r}")
            return values[0]

        name = await self._guarded(read)
        table = self._profile.modes_from_wire
        if name not in table:
            raise CommandRejected(f"{self.name}: unknown mode {name!r} reported")
        return table[name]

    async def set_mode(self, vfo: Vfo, mode: Mode) -> None:
        """Set the VFO mode with the mode's passband.

        Raises:
            CommandRejected: If the profile does not offer ``mode``; nothing is sent.
        """
        if mode not in self._profile.modes:
            raise CommandRejected(
                f"{self.name}: mode {mode.name} is not supported by the "
                f"{self._profile_name} profile"
            )
        args = f"{_WIRE_MODES[mode]} {_PASSBANDS_HZ[mode]}"
        await self._guarded(lambda: self._set(vfo, "M", args))

    async def set_ptt(self, on: bool) -> None:
        """Key or unkey the transmitter.

        Raises:
            NotImplementedError: If the profile has no PTT.
        """
        if not self._profile.ptt:
            raise NotImplementedError(f"{self.name}: PTT not supported")
        await self._guarded(lambda: self._request(Vfo.CURRENT, "T", "1" if on else "0"))

    async def set_subtone(self, hz: float | None) -> None:
        """Set the CTCSS tone in hertz on the uplink VFO, or clear it with ``None``.

        The uplink VFO is the one :meth:`configure` was last given, SUB when the radio
        holds both roles, and the current VFO before any assignment.

        Raises:
            NotImplementedError: If the profile has no subtone command.
        """
        if not self._profile.subtone:
            raise NotImplementedError(f"{self.name}: subtone not supported")
        tenths = 0 if hz is None else round(hz * 10)
        await self._guarded(lambda: self._request(self._uplink_vfo, "C", str(tenths)))

    async def set_recording(self, on: bool) -> None:
        """Start or stop the application's recorder with a bare ``AOS`` or ``LOS`` line.

        Raises:
            NotImplementedError: If the profile has no recorder; nothing is sent.
            CommandRejected: If the application refuses the command.
            OSError: If the reply is not a bare ``RPRT 0``.
        """
        if not self._profile.recording:
            raise NotImplementedError(f"{self.name}: recording not supported")
        command = "AOS" if on else "LOS"
        lines = await self._guarded(lambda: self._client.request_lines(command, 1))
        if lines:
            raise OSError(f"{self.name}: unexpected reply {lines!r} to {command}")

    async def configure(self, assignment: RoleAssignment) -> None:
        """Turn satellite mode on for both roles and off for one, and record the uplink VFO.

        A rig that answers the satellite mode command as unsupported is left as it is. A
        profile without satellite mode sends nothing. :meth:`set_subtone` uses the
        assignment's uplink VFO, or the current VFO when the radio does not transmit.
        """
        self._uplink_vfo = assignment.vfos.get(Role.UPLINK, Vfo.CURRENT)
        if not self._profile.sat_mode:
            return
        both = {Role.UPLINK, Role.DOWNLINK} <= set(assignment.roles)
        with contextlib.suppress(NotImplementedError):
            await self._guarded(
                lambda: self._request(Vfo.CURRENT, "U", f"SATMODE {1 if both else 0}")
            )

    def health(self) -> DeviceHealth:
        """Return the cached connection health."""
        return self._health
