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

    Errors: a method raises ``stams.drivers.errors.CommandRejected`` when the device
    refuses the input (out of coverage, out of range, unsupported mode) and
    ``NotImplementedError`` for a command the device lacks; both leave the device
    connected. Link faults (I/O errors, timeouts) raise ``OSError`` or
    ``TimeoutError``, and the supervisor then reconnects.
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

    async def park(self) -> None:
        """Move to the home position."""
        ...

    def health(self) -> DeviceHealth:
        """Return the current connection health."""
        ...
