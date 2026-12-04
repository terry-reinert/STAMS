"""Radio-facing types shared by configuration and drivers."""

from enum import StrEnum
from typing import Protocol, Self, runtime_checkable

from pydantic import BaseModel, model_validator

from stams.drivers.health import DeviceHealth


class Role(StrEnum):
    """Function a device performs in the station."""

    UPLINK = "uplink"
    DOWNLINK = "downlink"
    ROTATOR = "rotator"


class FrequencyRange(BaseModel):
    """Inclusive-low frequency span a device can tune.

    Attributes:
        low_hz: Lower bound in hertz.
        high_hz: Upper bound in hertz; must exceed ``low_hz``.
    """

    low_hz: int
    high_hz: int

    @model_validator(mode="after")
    def _low_below_high(self) -> Self:
        if self.low_hz >= self.high_hz:
            msg = f"low_hz ({self.low_hz}) must be less than high_hz ({self.high_hz})"
            raise ValueError(msg)
        return self


class Vfo(StrEnum):
    """Radio VFO selector; ``A``/``B`` and ``CURRENT`` are aliases a driver resolves."""

    MAIN = "main"
    SUB = "sub"
    A = "a"
    B = "b"
    CURRENT = "current"


class Mode(StrEnum):
    """Operating mode."""

    LSB = "lsb"
    USB = "usb"
    CW = "cw"
    CWR = "cwr"
    FM = "fm"
    AM = "am"
    DATA = "data"


class RadioCapabilities(BaseModel):
    """What a radio can do.

    Attributes:
        full_duplex: Whether it transmits and receives at once.
        sat_mode: Whether it has a satellite mode.
        ptt: Whether PTT can be keyed over the control link.
        vfo_readback: Whether the dial frequency can be read back.
        subtone: Whether a CTCSS tone can be set.
        recording: Whether the application can start and stop a recorder on command.
        modes: Supported operating modes.
        min_step_hz: Smallest frequency step.
        coverage: Tunable ranges per role.
    """

    full_duplex: bool
    sat_mode: bool
    ptt: bool
    vfo_readback: bool
    subtone: bool
    recording: bool = False
    modes: list[Mode]
    min_step_hz: int
    coverage: dict[Role, list[FrequencyRange]]


class RoleAssignment(BaseModel):
    """Which roles a radio plays for a pass and the VFO each uses.

    Attributes:
        roles: Roles this radio performs.
        vfos: VFO used for each role.
    """

    roles: list[Role]
    vfos: dict[Role, Vfo]


@runtime_checkable
class Radio(Protocol):
    """Transceiver or receiver driver.

    Contract:

    - no I/O in __init__: the constructor only stores validated settings. Settings
      validation builds a throwaway station, so constructors run outside a pass.
      ``connect()`` opens the link.
    - Every network or serial operation has a timeout. ``DeviceSupervisor.stop()``
      waits for an in-flight call instead of cancelling it, so a call without a
      timeout can hang shutdown.
    - A method raises ``stams.drivers.errors.CommandRejected`` when the device
      refuses the input (frequency out of coverage, unsupported mode) and
      ``NotImplementedError`` for an optional command the device lacks, which the
      supervisor turns into ``CommandRejected``; both leave the device connected. Let
      link faults (``OSError``, ``TimeoutError``) propagate: the supervisor then marks
      the device faulted and reconnects.
    - ``health()`` is synchronous and returns cached state; it never touches the link.
    - ``capabilities`` may depend on the settings given to the constructor.
    - ``settings_model`` is a pydantic model; the UI renders its JSON schema.

    See ``docs/drivers.md``.
    """

    settings_model: type[BaseModel]
    capabilities: RadioCapabilities

    def __init__(self, name: str, settings: BaseModel) -> None:
        """Create the driver from validated ``settings_model`` settings."""
        ...

    async def connect(self) -> None:
        """Open the connection to the device."""
        ...

    async def close(self) -> None:
        """Close the connection to the device."""
        ...

    async def get_frequency(self, vfo: Vfo) -> int:
        """Return the VFO frequency in hertz."""
        ...

    async def set_frequency(self, vfo: Vfo, hz: int) -> None:
        """Tune the VFO to ``hz``."""
        ...

    async def get_mode(self, vfo: Vfo) -> Mode | None:
        """Return the VFO operating mode, or ``None`` when the radio reports one STAMS lacks."""
        ...

    async def set_mode(self, vfo: Vfo, mode: Mode) -> None:
        """Set the VFO operating mode."""
        ...

    async def set_ptt(self, on: bool) -> None:
        """Key or unkey the transmitter; the station layer applies the PTT policy."""
        ...

    async def set_subtone(self, hz: float | None) -> None:
        """Set the CTCSS tone or clear it with ``None``; raises if unsupported."""
        ...

    async def set_recording(self, on: bool) -> None:
        """Start (``True``) or stop the application's recorder at AOS and LOS.

        Raises ``NotImplementedError`` when the radio has no recorder.
        """
        ...

    async def configure(self, assignment: RoleAssignment) -> None:
        """Prepare the radio for a pass with the given role assignment.

        Does what the radio supports, such as switching satellite mode on or off, and
        skips the rest: a radio without satellite mode sends nothing. Never raises
        ``NotImplementedError``.
        """
        ...

    def health(self) -> DeviceHealth:
        """Return the current connection health."""
        ...
