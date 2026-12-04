"""In-memory radio for tests, demo mode, and the UI."""

from pydantic import BaseModel

from stams.drivers.errors import CommandRejected
from stams.drivers.health import DeviceHealth, DeviceState
from stams.drivers.radio import (
    FrequencyRange,
    Mode,
    RadioCapabilities,
    Role,
    RoleAssignment,
    Vfo,
)

_ALIASES = {Vfo.A: Vfo.MAIN, Vfo.B: Vfo.SUB, Vfo.CURRENT: Vfo.MAIN}


class SimRadioSettings(BaseModel):
    """Settings for :class:`SimRadio`.

    Attributes:
        full_duplex: Whether the simulated radio transmits and receives at once.
        coverage_mhz: Tunable ``(low, high)`` ranges in megahertz.
    """

    full_duplex: bool = True
    coverage_mhz: list[tuple[float, float]] = [(144, 148), (430, 450)]


class SimRadio:
    """Simulated radio holding VFO state in memory.

    Attributes:
        commands: Every driver call made, as a short string.
    """

    settings_model = SimRadioSettings

    def __init__(self, name: str, settings: BaseModel) -> None:
        """Create the simulated radio.

        Args:
            name: Device name from the station configuration.
            settings: A :class:`SimRadioSettings` instance.

        Raises:
            TypeError: If ``settings`` is not a :class:`SimRadioSettings`.
        """
        if not isinstance(settings, SimRadioSettings):
            raise TypeError(f"{name}: expected SimRadioSettings, got {type(settings).__name__}")
        self.name = name
        self._ranges = [
            FrequencyRange(low_hz=round(low * 1e6), high_hz=round(high * 1e6))
            for low, high in settings.coverage_mhz
        ]
        self.capabilities = RadioCapabilities(
            full_duplex=settings.full_duplex,
            sat_mode=True,
            ptt=True,
            vfo_readback=True,
            subtone=True,
            recording=True,
            modes=list(Mode),
            min_step_hz=1,
            coverage={Role.UPLINK: list(self._ranges), Role.DOWNLINK: list(self._ranges)},
        )
        self.commands: list[str] = []
        self._frequency = {Vfo.MAIN: 145_800_000, Vfo.SUB: 435_000_000}
        self._mode = {Vfo.MAIN: Mode.FM, Vfo.SUB: Mode.FM}
        self._health = DeviceHealth(state=DeviceState.DISCONNECTED)

    def _set_state(self, state: DeviceState) -> None:
        self._health = DeviceHealth(state=state)

    def _require_connected(self) -> None:
        if self._health.state is not DeviceState.CONNECTED:
            raise RuntimeError("not connected")

    @staticmethod
    def _resolve(vfo: Vfo) -> Vfo:
        return _ALIASES.get(vfo, vfo)

    async def connect(self) -> None:
        """Mark the radio connected."""
        self._set_state(DeviceState.CONNECTED)

    async def close(self) -> None:
        """Mark the radio disconnected."""
        self._set_state(DeviceState.DISCONNECTED)

    async def get_frequency(self, vfo: Vfo) -> int:
        """Return the VFO frequency in hertz."""
        self._require_connected()
        return self._frequency[self._resolve(vfo)]

    async def set_frequency(self, vfo: Vfo, hz: int) -> None:
        """Tune a VFO.

        Raises:
            CommandRejected: If ``hz`` is outside the configured coverage.
        """
        self._require_connected()
        if not any(r.low_hz <= hz <= r.high_hz for r in self._ranges):
            coverage = [(r.low_hz, r.high_hz) for r in self._ranges]
            raise CommandRejected(f"{vfo.name} frequency {hz} Hz is outside coverage {coverage}")
        self._frequency[self._resolve(vfo)] = hz
        self.commands.append(f"set_frequency {vfo.name} {hz}")

    async def get_mode(self, vfo: Vfo) -> Mode:
        """Return the VFO operating mode."""
        self._require_connected()
        return self._mode[self._resolve(vfo)]

    async def set_mode(self, vfo: Vfo, mode: Mode) -> None:
        """Set the VFO operating mode."""
        self._require_connected()
        self._mode[self._resolve(vfo)] = mode
        self.commands.append(f"set_mode {vfo.name} {mode.name}")

    async def set_ptt(self, on: bool) -> None:
        """Record a PTT change."""
        self._require_connected()
        self.commands.append(f"ptt {'on' if on else 'off'}")

    async def set_subtone(self, hz: float | None) -> None:
        """Record a subtone change.

        Raises:
            NotImplementedError: If the capabilities do not include subtone.
        """
        self._require_connected()
        if not self.capabilities.subtone:
            raise NotImplementedError(f"{self.name}: subtone not supported")
        self.commands.append(f"set_subtone {hz}")

    async def set_recording(self, on: bool) -> None:
        """Record a recorder start or stop.

        Raises:
            NotImplementedError: If the capabilities do not include recording.
        """
        self._require_connected()
        if not self.capabilities.recording:
            raise NotImplementedError(f"{self.name}: recording not supported")
        self.commands.append(f"recording {'on' if on else 'off'}")

    async def configure(self, assignment: RoleAssignment) -> None:
        """Record the role assignment for the next pass."""
        self._require_connected()
        vfos = " ".join(f"{role.value}={vfo.name}" for role, vfo in assignment.vfos.items())
        self.commands.append(f"configure {vfos}")

    def health(self) -> DeviceHealth:
        """Return the current connection health."""
        return self._health

    def turn_dial(self, vfo: Vfo, delta_hz: int) -> None:
        """Shift a VFO as an operator turning the dial; logs no command.

        Bypasses the coverage and connection checks because it models the
        operator's hand on the dial, not a driver call.
        """
        self._frequency[self._resolve(vfo)] += delta_hz
