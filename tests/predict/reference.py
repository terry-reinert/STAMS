"""Hand-written look-angle reference that shares no code path with skyfield's frames.

Propagation uses the sgp4 library directly. Everything after that is plain arithmetic:
TEME to ECEF through Greenwich mean sidereal time (IAU 1982 polynomial), WGS84 geodetic to
ECEF, topocentric south-east-zenith rotation, then azimuth, elevation, range, and range rate.
Polar motion and nutation are ignored, which costs well under 0.01 degrees.
"""

import math
from dataclasses import dataclass
from datetime import datetime

from sgp4 import omm
from sgp4.api import Satrec, jday

from stams.catalog.models import ElementSet

WGS84_A_KM = 6378.137
WGS84_F = 1 / 298.257223563
EARTH_ROTATION_RAD_S = 7.292115146706979e-5


@dataclass(frozen=True)
class ReferenceLook:
    """Look angles from the hand-written reference."""

    azimuth_deg: float
    elevation_deg: float
    range_km: float
    range_rate_m_s: float


def gmst_rad(jd: float, fraction: float) -> float:
    """Greenwich mean sidereal time in radians (IAU 1982), UT1 taken as UTC."""
    t = ((jd - 2451545.0) + fraction) / 36525.0
    seconds = 67310.54841 + (876600.0 * 3600 + 8640184.812866) * t + 0.093104 * t**2 - 6.2e-6 * t**3
    return math.radians((seconds % 86400.0) / 240.0)


def geodetic_to_ecef_km(lat_deg: float, lon_deg: float, elevation_m: float) -> tuple[float, ...]:
    """Convert WGS84 geodetic coordinates to ECEF kilometres."""
    lat, lon = math.radians(lat_deg), math.radians(lon_deg)
    e2 = WGS84_F * (2 - WGS84_F)
    n = WGS84_A_KM / math.sqrt(1 - e2 * math.sin(lat) ** 2)
    h = elevation_m / 1000.0
    return (
        (n + h) * math.cos(lat) * math.cos(lon),
        (n + h) * math.cos(lat) * math.sin(lon),
        (n * (1 - e2) + h) * math.sin(lat),
    )


def _dot(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def reference_look(
    elements: ElementSet, when: datetime, lat_deg: float, lon_deg: float, elevation_m: float
) -> ReferenceLook:
    """Compute look angles for ``elements`` at UTC time ``when`` from a ground point."""
    sat = Satrec()
    omm.initialize(sat, elements.to_omm_dict())
    jd, fraction = jday(
        when.year,
        when.month,
        when.day,
        when.hour,
        when.minute,
        when.second + when.microsecond / 1e6,
    )
    error, r_teme, v_teme = sat.sgp4(jd, fraction)
    if error:
        raise ValueError(f"sgp4 error code {error}")

    theta = gmst_rad(jd, fraction)
    c, s = math.cos(theta), math.sin(theta)
    r = (c * r_teme[0] + s * r_teme[1], -s * r_teme[0] + c * r_teme[1], r_teme[2])
    v_rot = (c * v_teme[0] + s * v_teme[1], -s * v_teme[0] + c * v_teme[1], v_teme[2])
    v = (
        v_rot[0] + EARTH_ROTATION_RAD_S * r[1],
        v_rot[1] - EARTH_ROTATION_RAD_S * r[0],
        v_rot[2],
    )

    site = geodetic_to_ecef_km(lat_deg, lon_deg, elevation_m)
    rho = tuple(a - b for a, b in zip(r, site, strict=True))
    lat, lon = math.radians(lat_deg), math.radians(lon_deg)
    south = (math.sin(lat) * math.cos(lon), math.sin(lat) * math.sin(lon), -math.cos(lat))
    east = (-math.sin(lon), math.cos(lon), 0.0)
    zenith = (math.cos(lat) * math.cos(lon), math.cos(lat) * math.sin(lon), math.sin(lat))
    rho_s, rho_e, rho_z = _dot(rho, south), _dot(rho, east), _dot(rho, zenith)
    rng = math.sqrt(_dot(rho, rho))
    return ReferenceLook(
        azimuth_deg=math.degrees(math.atan2(rho_e, -rho_s)) % 360.0,
        elevation_deg=math.degrees(math.asin(rho_z / rng)),
        range_km=rng,
        range_rate_m_s=_dot(rho, v) / rng * 1000.0,
    )
