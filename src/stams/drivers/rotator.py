"""Rotator driver protocol and its value types."""

from typing import Protocol, runtime_checkable

from pydantic import BaseModel

from stams.drivers.health import DeviceHealth


class AzEl(BaseModel):
    """Antenna pointing direction.

    Attributes:
        azimuth_deg: Azimuth in degrees, clockwise from north.
        elevation_deg: Elevation in degrees above the horizon.
    """

    azimuth_deg: float
    elevation_deg: float


class RotatorCapabilities(BaseModel):
    """What a rotator can do.

    Attributes:
        az_min_deg: Lowest reachable azimuth.
        az_max_deg: Highest reachable azimuth.
        el_min_deg: Lowest reachable elevation.
        el_max_deg: Highest reachable elevation.
        resolution_deg: Smallest pointing step the rotator resolves.
        has_park: Whether the rotator has a native park command.
    """

    az_min_deg: float
    az_max_deg: float
    el_min_deg: float
    el_max_deg: float
    resolution_deg: float
    has_park: bool


@runtime_checkable
class Rotator(Protocol):
    """Azimuth/elevation rotator driver.

    Contract:

    - no I/O in __init__: the constructor only stores validated settings. Settings
      validation builds a throwaway station, so constructors run outside a pass.
      ``connect()`` opens the link.
    - Every network or serial operation has a timeout. ``DeviceSupervisor.stop()``
      waits for an in-flight call instead of cancelling it, so a call without a
      timeout can hang shutdown.
    - A method raises ``stams.drivers.errors.CommandRejected`` when the device
      refuses the input (target out of range) and ``NotImplementedError`` for an optional
      command the device lacks, which the supervisor turns into ``CommandRejected``;
      both leave the device connected. Let link faults
      (``OSError``, ``TimeoutError``) propagate: the supervisor then marks the device
      faulted and reconnects.
    - ``health()`` is synchronous and returns cached state; it never touches the link.
    - ``capabilities`` may depend on the settings given to the constructor.
    - ``settings_model`` is a pydantic model; the UI renders its JSON schema.

    See ``docs/drivers.md``.
    """

    settings_model: type[BaseModel]
    capabilities: RotatorCapabilities

    def __init__(self, name: str, settings: BaseModel) -> None:
        """Create the driver from validated ``settings_model`` settings."""
        ...

    async def connect(self) -> None:
        """Open the connection to the device."""
        ...

    async def close(self) -> None:
        """Close the connection to the device."""
        ...

    async def get_position(self) -> AzEl:
        """Return the current pointing direction."""
        ...

    async def set_position(self, target: AzEl) -> None:
        """Start moving toward ``target``."""
        ...

    async def stop(self) -> None:
        """Halt movement where the rotator currently points."""
        ...

    async def park(self) -> AzEl | None:
        """Move to the home position.

        Returns:
            The position moved to, in the device frame, or None when the device parks
            natively and does not report where its home is.
        """
        ...

    def health(self) -> DeviceHealth:
        """Return the current connection health."""
        ...
