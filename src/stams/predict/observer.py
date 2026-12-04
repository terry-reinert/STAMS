"""Ground observer position."""

from dataclasses import dataclass

from skyfield.api import wgs84
from skyfield.toposlib import GeographicPosition

from stams.config import Location


class LocationUnset(RuntimeError):  # noqa: N818 - names the condition, like SourceHalted
    """Pass prediction was requested before the station location was set."""

    def __init__(self) -> None:
        """Create the error."""
        super().__init__("location is not set")


@dataclass(frozen=True)
class Observer:
    """A named ground position on the WGS84 ellipsoid.

    Attributes:
        topos: Geographic position used for topocentric calculations.
        name: Station name.
    """

    topos: GeographicPosition
    name: str

    @classmethod
    def from_location(cls, loc: Location) -> Observer:
        """Build an observer from a configured station location."""
        topos = wgs84.latlon(
            latitude_degrees=loc.latitude,
            longitude_degrees=loc.longitude,
            elevation_m=loc.elevation_m,
        )
        return cls(topos=topos, name=loc.name)
