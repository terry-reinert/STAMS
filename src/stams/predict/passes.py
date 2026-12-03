"""Pass prediction: when a satellite is above the horizon and where it points."""

from datetime import UTC, datetime, timedelta

from pydantic import AwareDatetime, BaseModel
from skyfield.api import EarthSatellite

from stams.catalog.models import Satellite
from stams.predict.observer import Observer
from stams.predict.propagate import Look, look_at, satellite_from_elements, timescale

STALE_AFTER = timedelta(days=30)
SEARCH_SPAN = timedelta(hours=24)
RISE, CULMINATE, SET = 0, 1, 2


class Pass(BaseModel):
    """One visible pass of a satellite over an observer.

    Attributes:
        norad_id: Catalog number of the satellite.
        name: Satellite name.
        aos: Acquisition of signal, when the satellite rises above the horizon.
        aos_azimuth_deg: Azimuth at acquisition.
        max_time: Time of maximum elevation.
        max_elevation_deg: Elevation at ``max_time``.
        max_azimuth_deg: Azimuth at ``max_time``.
        los: Loss of signal, when the satellite sets below the horizon.
        los_azimuth_deg: Azimuth at loss of signal.
        duration_s: Seconds from ``aos`` to ``los``.
        stale: True when the element set was more than 30 days old at ``aos``.
        trackable: True when the satellite has elements and an active transponder.
        transponder_uuid: Default transponder to use for the pass, if any.
    """

    norad_id: int
    name: str
    aos: AwareDatetime
    aos_azimuth_deg: float
    max_time: AwareDatetime
    max_elevation_deg: float
    max_azimuth_deg: float
    los: AwareDatetime
    los_azimuth_deg: float
    duration_s: float
    stale: bool
    trackable: bool
    transponder_uuid: str | None


def find_passes(
    observer: Observer,
    satellite: Satellite,
    start: datetime,
    horizon: timedelta,
    min_elevation_deg: float,
) -> list[Pass]:
    """Predict passes that end within a window.

    A pass already in progress at ``start`` is returned with its true AOS. A pass
    still in progress at the end of the window is left for a later call with a
    later ``start``.

    Args:
        observer: Ground position.
        satellite: Satellite to predict; without elements there are no passes.
        start: Window start; must be timezone-aware.
        horizon: Window length.
        min_elevation_deg: Passes peaking below this elevation are dropped.

    Returns:
        Passes in chronological order.

    Raises:
        ValueError: If ``start`` is naive.
    """
    if start.tzinfo is None:
        raise ValueError(f"start must be timezone-aware UTC, got naive datetime {start!r}")
    if satellite.elements is None:
        return []

    sat = satellite_from_elements(satellite.elements)
    end = start + horizon
    if look_at(observer, sat, start).elevation_deg > 0:
        wide_end = start + max(horizon, SEARCH_SPAN)
        events = _events(observer, sat, start - SEARCH_SPAN, wide_end)
        aos, los, peaks = _in_progress_extent(events, start, end)
        max_look = _highest_look(observer, sat, peaks or [start])
        bounds = [(aos, max_look, los)]
    else:
        events = _events(observer, sat, start, end)
        bounds = []
    bounds += _complete_passes(observer, sat, events, start, end)
    return [
        _build_pass(observer, satellite, sat, b)
        for b in bounds
        if b[1].elevation_deg >= min_elevation_deg
    ]


def _complete_passes(
    observer: Observer,
    sat: EarthSatellite,
    events: list[tuple[datetime, int]],
    start: datetime,
    end: datetime,
) -> list[tuple[datetime, Look, datetime]]:
    """Group each rise to the next set into one pass that begins after ``start``, ends by ``end``.

    The pass peak is the highest culmination between the rise and the set, because a pass
    can report more than one culmination.
    """
    found = []
    rise: datetime | None = None
    peaks: list[datetime] = []
    for when, event in events:
        if event == RISE:
            rise, peaks = when, []
        elif event == CULMINATE and rise is not None:
            peaks.append(when)
        elif event == SET and rise is not None:
            if peaks and start < rise and when <= end:
                found.append((rise, _highest_look(observer, sat, peaks), when))
            rise, peaks = None, []
    return found


def _events(
    observer: Observer, sat: EarthSatellite, t0: datetime, t1: datetime
) -> list[tuple[datetime, int]]:
    """Rise, culminate and set events between two instants, as UTC datetimes."""
    ts = timescale()
    times, events = sat.find_events(
        observer.topos, ts.from_datetime(t0), ts.from_datetime(t1), altitude_degrees=0.0
    )
    return [(t.utc_datetime().astimezone(UTC), int(e)) for t, e in zip(times, events, strict=True)]


def _in_progress_extent(
    events: list[tuple[datetime, int]], start: datetime, end: datetime
) -> tuple[datetime, datetime, list[datetime]]:
    """Find AOS, LOS and culmination times of the pass under way at ``start``.

    The AOS is the last rise before ``start``, else ``start``. The LOS is the first set
    after ``start``, else ``end``, so a satellite that never sets still yields one pass
    spanning the window.
    """
    aos = max((when for when, event in events if event == RISE and when <= start), default=start)
    los = min((when for when, event in events if event == SET and when > start), default=end)
    peaks = [when for when, event in events if event == CULMINATE and aos < when < los]
    return aos, los, peaks


def _highest_look(observer: Observer, sat: EarthSatellite, times: list[datetime]) -> Look:
    return max((look_at(observer, sat, when) for when in times), key=lambda k: k.elevation_deg)


def _build_pass(
    observer: Observer,
    satellite: Satellite,
    sat: EarthSatellite,
    bounds: tuple[datetime, Look, datetime],
) -> Pass:
    aos, max_look, los = bounds
    elements = satellite.elements
    if elements is None:
        raise ValueError(f"satellite {satellite.norad_id} has no elements")
    transponder = satellite.default_transponder
    return Pass(
        norad_id=satellite.norad_id,
        name=satellite.name,
        aos=aos,
        aos_azimuth_deg=look_at(observer, sat, aos).azimuth_deg,
        max_time=max_look.time,
        max_elevation_deg=max_look.elevation_deg,
        max_azimuth_deg=max_look.azimuth_deg,
        los=los,
        los_azimuth_deg=look_at(observer, sat, los).azimuth_deg,
        duration_s=(los - aos).total_seconds(),
        stale=(aos - elements.epoch) > STALE_AFTER,
        trackable=satellite.trackable,
        transponder_uuid=transponder.uuid if transponder is not None else None,
    )


def pass_points(
    observer: Observer, sat: EarthSatellite, p: Pass, step_s: float = 1.0
) -> list[Look]:
    """Sample look angles across a pass.

    Args:
        observer: Ground position.
        sat: Satellite that made the pass.
        p: Pass to sample.
        step_s: Seconds between samples; must be positive.

    Returns:
        Looks from ``p.aos`` to ``p.los`` inclusive. The last look is exactly at
        ``p.los`` even when it is off the step grid.

    Raises:
        ValueError: If ``step_s`` is not positive.
    """
    if step_s <= 0:
        raise ValueError(f"step_s must be positive, got {step_s}")
    step = timedelta(seconds=step_s)
    points = []
    when = p.aos
    while when < p.los:
        points.append(look_at(observer, sat, when))
        when += step
    points.append(look_at(observer, sat, p.los))
    return points
