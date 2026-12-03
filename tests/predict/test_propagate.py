"""Tests for propagation, look angles, and the Doppler sign convention."""

import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from skyfield.iokit import Loader

from stams.catalog.models import ElementSet
from stams.catalog.omm import parse_omm_csv
from stams.config import Location
from stams.predict.observer import Observer
from stams.predict.propagate import (
    Look,
    doppler_shift_hz,
    look_at,
    satellite_from_elements,
    timescale,
)
from tests.predict.reference import reference_look

FIXTURE = Path(__file__).parent.parent / "fixtures" / "celestrak_amateur_sample.csv"
STATION = Location(name="Boulder", latitude=40.015, longitude=-105.27, elevation_m=1655.0)
FETCHED = datetime(2026, 12, 1, 20, 0, tzinfo=UTC)


@pytest.fixture
def iss() -> ElementSet:
    elements, _ = parse_omm_csv(FIXTURE.read_text(), "fixture", FETCHED)
    return next(e for e in elements if e.norad_id == 25544)


def test_look_at_iss_fixture_matches_reference(iss: ElementSet) -> None:
    when = iss.epoch + timedelta(hours=1)
    expected = reference_look(iss, when, STATION.latitude, STATION.longitude, STATION.elevation_m)

    look = look_at(Observer.from_location(STATION), satellite_from_elements(iss), when)

    assert look.time == when
    assert look.azimuth_deg == pytest.approx(expected.azimuth_deg, abs=0.5)
    assert look.elevation_deg == pytest.approx(expected.elevation_deg, abs=0.5)
    assert look.range_km == pytest.approx(expected.range_km, abs=5.0)
    assert look.range_rate_m_s == pytest.approx(expected.range_rate_m_s, abs=20.0)


def _first_pass_samples(iss: ElementSet) -> list[Look]:
    observer = Observer.from_location(STATION)
    sat = satellite_from_elements(iss)
    when = iss.epoch
    while look_at(observer, sat, when).elevation_deg <= 0:
        when += timedelta(seconds=30)
    samples = []
    while (look := look_at(observer, sat, when)).elevation_deg > 0:
        samples.append(look)
        when += timedelta(seconds=30)
    return samples


def test_look_at_during_pass_matches_reference(iss: ElementSet) -> None:
    samples = _first_pass_samples(iss)
    look = max(samples, key=lambda s: s.elevation_deg)
    expected = reference_look(
        iss, look.time, STATION.latitude, STATION.longitude, STATION.elevation_m
    )

    assert look.elevation_deg > 0
    assert look.azimuth_deg == pytest.approx(expected.azimuth_deg, abs=0.5)
    assert look.elevation_deg == pytest.approx(expected.elevation_deg, abs=0.5)
    assert look.range_km == pytest.approx(expected.range_km, abs=5.0)
    assert look.range_rate_m_s == pytest.approx(expected.range_rate_m_s, abs=20.0)


def test_range_rate_sign_negative_when_approaching(iss: ElementSet) -> None:
    samples = _first_pass_samples(iss)
    culmination = max(range(len(samples)), key=lambda i: samples[i].elevation_deg)
    assert 0 < culmination < len(samples) - 1

    assert samples[culmination // 2].range_rate_m_s < 0
    assert samples[(culmination + len(samples)) // 2].range_rate_m_s > 0


def test_doppler_shift_positive_when_approaching() -> None:
    assert doppler_shift_hz(145_800_000, -7000.0) == pytest.approx(3404.3, abs=1.0)
    assert doppler_shift_hz(145_800_000, 7000.0) == pytest.approx(-3404.3, abs=1.0)
    assert doppler_shift_hz(145_800_000, 0.0) == 0.0


def test_timescale_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise OSError("network access is not allowed")

    monkeypatch.setattr(Loader, "download", refuse)
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    timescale.cache_clear()

    assert timescale().utc(2026, 12, 1).utc_datetime().year == 2026


def test_timescale_is_cached() -> None:
    assert timescale() is timescale()


def test_look_at_rejects_naive_datetime(iss: ElementSet) -> None:
    observer = Observer.from_location(STATION)
    with pytest.raises(ValueError, match="timezone-aware"):
        look_at(observer, satellite_from_elements(iss), datetime(2026, 12, 1, 13, 0))


def test_observer_from_location_keeps_name() -> None:
    assert Observer.from_location(STATION).name == "Boulder"
