"""Tests for rotator path planning."""

from hypothesis import example, given
from hypothesis import strategies as st

from stams.drivers.rotator import AzEl, RotatorCapabilities
from stams.tracker.path import PathMode, plan_path, unwrap

G5500 = RotatorCapabilities(
    az_min_deg=0, az_max_deg=450, el_min_deg=0, el_max_deg=180, resolution_deg=1, has_park=False
)
AZ360 = RotatorCapabilities(
    az_min_deg=0, az_max_deg=360, el_min_deg=0, el_max_deg=90, resolution_deg=1, has_park=False
)
AZ360_FLIP = RotatorCapabilities(
    az_min_deg=0, az_max_deg=360, el_min_deg=0, el_max_deg=180, resolution_deg=1, has_park=False
)


def test_unwrap_keeps_track_continuous_across_north():
    assert unwrap([350, 355, 0, 5, 10]) == [350, 355, 360, 365, 370]
    assert unwrap([10, 5, 0, 355, 350]) == [10, 5, 0, -5, -10]


def test_north_crossing_pass_uses_overlap_on_450_rotator():
    plan = plan_path([340, 350, 0, 10, 20], [5, 20, 40, 20, 5], G5500, 75)
    assert plan.mode is PathMode.OVERLAP
    assert [plan.commanded(a, 0).azimuth_deg for a in (340, 0, 20)] == [340, 360, 380]


def test_high_pass_flips_on_180_elevation_rotator():
    plan = plan_path([170, 175, 180, 185, 190], [10, 50, 85, 50, 10], G5500, 75)
    assert plan.mode is PathMode.FLIP
    assert plan.commanded(180, 85) == AzEl(azimuth_deg=360, elevation_deg=95)


def test_north_crossing_without_overlap_or_flip_marks_crosses_stop():
    plan = plan_path([350, 0, 10], [10, 30, 10], AZ360, 75)
    assert plan.mode is PathMode.NORMAL and plan.crosses_stop


def test_flip_track_crossing_north_uses_overlap_window():
    plan = plan_path([170, 175, 180, 185, 190], [10, 50, 85, 50, 10], G5500, 75)
    assert [plan.commanded(a, 0).azimuth_deg for a in (170, 180, 190)] == [350, 360, 370]


def test_track_touching_north_exactly_uses_overlap():
    plan = plan_path([350, 355, 0], [10, 30, 10], AZ360, 75)
    assert plan.mode is PathMode.OVERLAP
    assert [plan.commanded(a, 0).azimuth_deg for a in (350, 355, 0)] == [350, 355, 360]


def test_flip_track_touching_north_exactly_wraps():
    plan = plan_path([170, 175, 180], [10, 85, 10], G5500, 75)
    assert plan.mode is PathMode.FLIP
    assert [plan.commanded(a, 0).azimuth_deg for a in (170, 175, 180)] == [350, 355, 360]


def test_descending_high_pass_flips_through_overlap_window():
    plan = plan_path([190, 185, 180, 175, 170], [10, 50, 85, 50, 10], G5500, 75)
    assert plan.mode is PathMode.FLIP
    assert [plan.commanded(a, 0).azimuth_deg for a in (190, 180, 170)] == [370, 360, 350]


def test_descending_north_crossing_overlaps():
    plan = plan_path([10, 5, 0, 355, 350], [5, 20, 40, 20, 5], G5500, 75)
    assert plan.mode is PathMode.OVERLAP
    assert [plan.commanded(a, 0).azimuth_deg for a in (10, 0, 350)] == [370, 360, 350]


def test_subnormal_azimuth_after_zero_stays_in_the_window():
    azimuths = [0.0, 0.0, 0.0, 1.9332871471908664e-160, 359.0]
    plan = plan_path(azimuths, [0.0] * 5, G5500, 75)
    assert [plan.commanded(a, 0).azimuth_deg for a in azimuths] == [360, 360, 360, 360, 359]


def test_flip_that_would_cross_the_stop_falls_back_to_normal():
    plan = plan_path([170, 175, 180, 185, 190], [10, 60, 80, 60, 10], AZ360_FLIP, 75)
    assert plan.mode is PathMode.NORMAL
    assert not plan.crosses_stop


def test_high_north_pass_prefers_flip_over_overlap():
    plan = plan_path([350, 355, 0, 5, 10], [10, 60, 80, 60, 10], G5500, 75)
    assert plan.mode is PathMode.FLIP
    assert plan.commanded(0, 80) == AzEl(azimuth_deg=180, elevation_deg=100)


def test_low_pass_on_flip_rotator_stays_normal():
    plan = plan_path([100, 110, 120], [5, 40, 5], G5500, 75)
    assert plan.mode is PathMode.NORMAL and not plan.crosses_stop


@st.composite
def tracks(draw):
    samples = draw(
        st.lists(st.tuples(st.floats(-10, 10), st.floats(0, 89)), min_size=5, max_size=300)
    )
    azimuth = draw(st.floats(0, 359.9))
    azimuths, elevations = [], []
    for step, elevation in samples:
        azimuth = (azimuth + step) % 360
        azimuths.append(azimuth)
        elevations.append(elevation)
    return azimuths, elevations


@given(tracks())
@example(([0.0, 0.0, 0.0, 1.9332871471908664e-160, 359.0], [0.0] * 5))
@example(([358.0, 359.0, 0.0, 1.0, 2.0], [80.0] * 5))
@example(([2.0, 1.0, 0.0, 359.0, 358.0], [80.0] * 5))
@example(([178.0, 179.0, 180.0, 181.0, 182.0], [80.0] * 5))
@example(([182.0, 181.0, 180.0, 179.0, 178.0], [80.0] * 5))
@example(([358.0, 359.0, 0.0, 1.0, 2.0], [10.0] * 5))
@example(([2.0, 1.0, 0.0, 359.0, 358.0], [10.0] * 5))
def test_overlap_and_flip_never_jump(track):
    azimuths, elevations = track
    for caps in (G5500, AZ360, AZ360_FLIP):
        plan = plan_path(azimuths, elevations, caps, 75)
        commanded = [plan.commanded(a, e) for a, e in zip(azimuths, elevations, strict=True)]
        assert all(0 <= c.elevation_deg <= 180 for c in commanded)
        if plan.crosses_stop:
            continue
        for i in range(1, len(azimuths)):
            raw = abs((azimuths[i] - azimuths[i - 1] + 180) % 360 - 180)
            jump = abs(commanded[i].azimuth_deg - commanded[i - 1].azimuth_deg)
            assert jump <= raw + 1e-6
