"""Propagation, look angles, and Doppler shift."""

from datetime import datetime
from functools import cache

from pydantic import AwareDatetime, BaseModel
from skyfield.api import EarthSatellite, load
from skyfield.timelib import Timescale

from stams.catalog.models import ElementSet
from stams.predict.observer import Observer

SPEED_OF_LIGHT_M_S = 299_792_458.0


@cache
def timescale() -> Timescale:
    """Return the shared timescale, built from bundled data so no network is used."""
    return load.timescale(builtin=True)


class Look(BaseModel):
    """Where a satellite appears from an observer at one instant.

    Attributes:
        time: UTC-aware instant of the observation.
        azimuth_deg: Degrees clockwise from true north.
        elevation_deg: Degrees above the horizon.
        range_km: Straight-line distance to the satellite.
        range_rate_m_s: Rate of change of range, positive when receding.
    """

    time: AwareDatetime
    azimuth_deg: float
    elevation_deg: float
    range_km: float
    range_rate_m_s: float


def satellite_from_elements(elements: ElementSet) -> EarthSatellite:
    """Build a propagatable satellite from an element set."""
    return EarthSatellite.from_omm(timescale(), elements.to_omm_dict())


def look_at(observer: Observer, sat: EarthSatellite, when: datetime) -> Look:
    """Compute the look angles of ``sat`` from ``observer`` at ``when``.

    Args:
        observer: Ground position.
        sat: Satellite to observe.
        when: Instant of observation; must be timezone-aware.

    Returns:
        The look angles, with range rate positive while the satellite recedes.

    Raises:
        ValueError: If ``when`` is naive.
    """
    if when.tzinfo is None:
        raise ValueError(f"when must be timezone-aware UTC, got naive datetime {when!r}")
    t = timescale().from_datetime(when)
    alt, az, distance, _alt_rate, _az_rate, range_rate = (
        (sat - observer.topos).at(t).frame_latlon_and_rates(observer.topos)
    )
    return Look(
        time=when,
        azimuth_deg=az.degrees,
        elevation_deg=alt.degrees,
        range_km=distance.km,
        range_rate_m_s=range_rate.m_per_s,
    )


def doppler_shift_hz(frequency_hz: int, range_rate_m_s: float) -> float:
    """Return the Doppler shift of a received signal.

    A positive shift means the received signal is higher than transmitted. That
    happens while the satellite approaches, when the range rate is negative.

    Args:
        frequency_hz: Transmitted frequency in hertz.
        range_rate_m_s: Range rate in metres per second, positive when receding.

    Returns:
        Received frequency minus transmitted frequency, in hertz.
    """
    return -frequency_hz * range_rate_m_s / SPEED_OF_LIGHT_M_S
