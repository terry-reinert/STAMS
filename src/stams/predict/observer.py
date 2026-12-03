"""Ground observer position."""

from dataclasses import dataclass

from skyfield.api import wgs84
from skyfield.toposlib import GeographicPosition

from stams.config import Location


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
