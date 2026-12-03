"""Tests for pass prediction."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from stams.catalog.models import ElementSet, Satellite, Transponder
from stams.catalog.omm import parse_omm_csv
from stams.config import Location, SatelliteConfig
from stams.predict import passes as passes_module
from stams.predict.observer import Observer
from stams.predict.passes import CULMINATE, RISE, SET, Pass, find_passes, pass_points
from stams.predict.propagate import look_at, satellite_from_elements

FIXTURE = Path(__file__).parent.parent / "fixtures" / "celestrak_amateur_sample.csv"
STATION = Location(name="Boulder", latitude=40.015, longitude=-105.27, elevation_m=1655.0)
FETCHED = datetime(2026, 12, 1, 20, 0, tzinfo=UTC)
DAY = timedelta(days=1)


@pytest.fixture
def iss() -> ElementSet:
    elements, _ = parse_omm_csv(FIXTURE.read_text(), "fixture", FETCHED)
    return next(e for e in elements if e.norad_id == 25544)


@pytest.fixture
def observer() -> Observer:
    return Observer.from_location(STATION)


def _transponder(uuid: str, status: str = "active") -> Transponder:
    return Transponder(
        uuid=uuid,
        norad_id=25544,
        description="FM voice",
        kind="transceiver",
        uplink_low_hz=145_200_000,
        uplink_high_hz=None,
        downlink_low_hz=437_800_000,
        downlink_high_hz=None,
        uplink_mode="FM",
        downlink_mode="FM",
        inverting=False,
        baud=None,
        subtone_hz=None,
        callsign=None,
        status=status,  # ty: ignore[invalid-argument-type]
        source="fixture",
    )


def _satellite(
    elements: ElementSet | None, transponders: list[Transponder] | None = None
) -> Satellite:
    return Satellite(
        norad_id=25544,
        name="ISS (ZARYA)",
        elements=elements,
        transponders=[_transponder("tx-1")] if transponders is None else transponders,
        config=SatelliteConfig(norad_id=25544),
    )


def _bisect_crossing(
    elevation_at: Callable[[datetime], float], below: datetime, above: datetime
) -> datetime:
    """Narrow a horizon crossing between ``below`` and ``above`` to one second."""
    while abs(above - below) > timedelta(seconds=1):
        mid = below + (above - below) / 2
        if elevation_at(mid) > 0:
            above = mid
        else:
            below = mid
    return above if above > below else below


def _scan_first_pass(observer: Observer, elements: ElementSet) -> tuple[datetime, datetime, float]:
    """Find AOS, LOS and peak elevation of the first full pass by coarse scan then bisection."""
    sat = satellite_from_elements(elements)

    def elevation_at(when: datetime) -> float:
        return look_at(observer, sat, when).elevation_deg

    step = timedelta(seconds=10)
    when = elements.epoch
    while elevation_at(when) > 0:
        when += step
    while elevation_at(when) <= 0:
        when += step
    aos = _bisect_crossing(elevation_at, when - step, when)
    peak = 0.0
    while (elevation := elevation_at(when)) > 0:
        peak = max(peak, elevation)
        when += step
    los = _bisect_crossing(elevation_at, when, when - step)
    return aos, los, peak


def test_finds_known_iss_pass_within_seconds(iss: ElementSet, observer: Observer) -> None:
    aos, los, peak = _scan_first_pass(observer, iss)

    passes = find_passes(observer, _satellite(iss), iss.epoch, DAY, 0.0)

    first = next(p for p in passes if p.los > aos)
    assert abs((first.aos - aos).total_seconds()) < 15
    assert abs((first.los - los).total_seconds()) < 15
    assert first.max_elevation_deg == pytest.approx(peak, abs=0.5)
    assert first.norad_id == 25544
    assert first.name == "ISS (ZARYA)"
    assert first.duration_s == pytest.approx((first.los - first.aos).total_seconds())
    assert first.aos < first.max_time < first.los
    assert first.stale is False
    assert first.trackable is True
    assert first.transponder_uuid == "tx-1"


def test_filters_below_min_elevation(iss: ElementSet, observer: Observer) -> None:
    sat = _satellite(iss)
    everything = find_passes(observer, sat, iss.epoch, DAY, 0.0)
    peaks = sorted(p.max_elevation_deg for p in everything)
    assert len(peaks) >= 3
    threshold = peaks[len(peaks) // 2]

    kept = find_passes(observer, sat, iss.epoch, DAY, threshold)

    assert 0 < len(kept) < len(everything)
    assert all(p.max_elevation_deg >= threshold for p in kept)


def test_stale_flag_when_elements_old(iss: ElementSet, observer: Observer) -> None:
    start = iss.epoch + timedelta(days=40)

    passes = find_passes(observer, _satellite(iss), start, DAY, 0.0)

    assert passes
    assert all(p.stale for p in passes)


def test_in_progress_pass_included_with_true_aos(iss: ElementSet, observer: Observer) -> None:
    sat = _satellite(iss)
    original = next(p for p in find_passes(observer, sat, iss.epoch, DAY, 0.0))
    midway = original.aos + (original.los - original.aos) / 2

    passes = find_passes(observer, sat, midway, timedelta(hours=3), 0.0)

    assert _within_a_second(passes[0].aos, original.aos)
    assert _within_a_second(passes[0].los, original.los)
    assert passes[0].max_elevation_deg == pytest.approx(original.max_elevation_deg, abs=0.01)


def test_in_progress_pass_after_culmination_keeps_true_maximum(
    iss: ElementSet, observer: Observer
) -> None:
    sat = _satellite(iss)
    original = next(p for p in find_passes(observer, sat, iss.epoch, DAY, 0.0))
    start = original.max_time + (original.los - original.max_time) / 2

    passes = find_passes(observer, sat, start, timedelta(hours=3), 0.0)

    assert _within_a_second(passes[0].aos, original.aos)
    assert _within_a_second(passes[0].max_time, original.max_time)


def test_pass_ending_before_start_is_not_returned(iss: ElementSet, observer: Observer) -> None:
    sat = _satellite(iss)
    original = next(p for p in find_passes(observer, sat, iss.epoch, DAY, 0.0))

    passes = find_passes(observer, sat, original.los + timedelta(seconds=5), DAY, 0.0)

    assert all(p.aos > original.los for p in passes)


def test_pass_truncated_by_horizon_is_dropped(iss: ElementSet, observer: Observer) -> None:
    sat = _satellite(iss)
    original = next(p for p in find_passes(observer, sat, iss.epoch, DAY, 0.0))

    passes = find_passes(
        observer, sat, original.aos - timedelta(minutes=1), timedelta(minutes=3), 0.0
    )

    assert passes == []


def test_no_elements_returns_no_passes(observer: Observer) -> None:
    assert find_passes(observer, _satellite(None, []), FETCHED, DAY, 0.0) == []


def test_naive_start_rejected(iss: ElementSet, observer: Observer) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        find_passes(observer, _satellite(iss), datetime(2026, 12, 1, 13, 0), DAY, 0.0)


def test_untrackable_satellite_without_transponder(iss: ElementSet, observer: Observer) -> None:
    sat = _satellite(iss, [_transponder("tx-9", status="inactive")])

    passes = find_passes(observer, sat, iss.epoch, DAY, 0.0)

    assert passes
    assert all(not p.trackable for p in passes)
    assert all(p.transponder_uuid is None for p in passes)


def _within_a_second(a: datetime, b: datetime) -> bool:
    return abs(a - b) < timedelta(seconds=1)


def _first_pass(observer: Observer, iss: ElementSet) -> Pass:
    return find_passes(observer, _satellite(iss), iss.epoch, DAY, 0.0)[0]


def test_pass_points_monotonic_time_and_bounded_angles(iss: ElementSet, observer: Observer) -> None:
    p = _first_pass(observer, iss)

    points = pass_points(observer, satellite_from_elements(iss), p, step_s=7.0)

    times = [pt.time for pt in points]
    assert times == sorted(set(times))
    assert times[0] == p.aos
    assert times[-1] == p.los
    assert all(0.0 <= pt.azimuth_deg < 360.0 for pt in points)
    assert all(-1.0 <= pt.elevation_deg <= 90.0 for pt in points)
    assert max(pt.elevation_deg for pt in points) == pytest.approx(p.max_elevation_deg, abs=0.5)


def test_pass_points_default_step_is_one_second(iss: ElementSet, observer: Observer) -> None:
    p = _first_pass(observer, iss)

    points = pass_points(observer, satellite_from_elements(iss), p)

    assert len(points) >= int(p.duration_s)
    assert points[1].time - points[0].time == timedelta(seconds=1)


def test_pass_points_rejects_non_positive_step(iss: ElementSet, observer: Observer) -> None:
    p = _first_pass(observer, iss)
    with pytest.raises(ValueError, match="step_s"):
        pass_points(observer, satellite_from_elements(iss), p, step_s=0.0)


def test_in_progress_pass_long_lookback(iss: ElementSet, observer: Observer) -> None:
    molniya = iss.model_copy(
        update={
            "mean_motion": 2.00574,
            "eccentricity": 0.74,
            "inclination": 63.4,
            "arg_of_pericenter": 270.0,
        }
    )
    sat = _satellite(molniya)
    long_pass = next(
        p
        for p in find_passes(observer, sat, molniya.epoch, 3 * DAY, 0.0)
        if p.duration_s > 3 * 3600
    )
    start = long_pass.aos + timedelta(hours=2)

    passes = find_passes(observer, sat, start, timedelta(hours=1), 0.0)

    assert _within_a_second(passes[0].aos, long_pass.aos)
    assert _within_a_second(passes[0].los, long_pass.los)
    assert passes[0].max_elevation_deg == pytest.approx(long_pass.max_elevation_deg, abs=0.01)


def test_permanently_visible_satellite_reports_window_pass(
    iss: ElementSet, observer: Observer
) -> None:
    geostationary = iss.model_copy(
        update={
            "mean_motion": 1.0027,
            "eccentricity": 0.0001,
            "inclination": 0.05,
            "ra_of_asc_node": 0.0,
            "arg_of_pericenter": 0.0,
            "mean_anomaly": 151.5,
        }
    )
    horizon = timedelta(hours=6)

    passes = find_passes(observer, _satellite(geostationary), iss.epoch, horizon, 10.0)

    assert len(passes) == 1
    assert passes[0].aos == iss.epoch
    assert passes[0].los == iss.epoch + horizon
    assert passes[0].max_elevation_deg > 40.0


@pytest.mark.parametrize("lower_first", [True, False])
def test_pass_with_two_culminations_is_kept(
    iss: ElementSet, observer: Observer, monkeypatch: pytest.MonkeyPatch, lower_first: bool
) -> None:
    sat = _satellite(iss)
    original = _first_pass(observer, iss)
    lower = original.aos + (original.max_time - original.aos) / 4
    if lower_first:
        culminations = [lower, original.max_time]
    else:
        culminations = [
            original.max_time,
            original.max_time + (original.los - original.max_time) / 2,
        ]
    events = [(original.aos, RISE)]
    events += [(when, CULMINATE) for when in culminations]
    events.append((original.los, SET))
    monkeypatch.setattr(passes_module, "_events", lambda *_args: events)

    found = find_passes(observer, sat, original.aos - timedelta(minutes=5), DAY, 0.0)

    assert len(found) == 1
    assert _within_a_second(found[0].aos, original.aos)
    assert _within_a_second(found[0].los, original.los)
    assert _within_a_second(found[0].max_time, original.max_time)
    assert found[0].max_elevation_deg == pytest.approx(original.max_elevation_deg, abs=0.01)
