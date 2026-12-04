"""Tests for verifying a park whose home the driver does not report."""

from stams.config import TrackerConfig
from stams.drivers.rotator import AzEl
from stams.tracker.park import ParkProgress, ParkSettle


def _settle() -> ParkSettle:
    return ParkSettle.from_config(TrackerConfig(stall_min_motion_deg=1, stall_seconds=15), 0)


def _pos(az: float, el: float = 0.0) -> AzEl:
    return AzEl(azimuth_deg=az, elevation_deg=el)


def test_motion_of_exactly_the_minimum_does_not_count():
    settle = _settle()
    assert settle.observe(1, _pos(50)) is ParkProgress.MOVING
    assert all(settle.observe(t, _pos(49)) is ParkProgress.MOVING for t in range(2, 15))
    assert settle.observe(15, _pos(49)) is ParkProgress.UNVERIFIED
    assert settle.unverified_reason == "park unverified: no motion in 15 s"


def test_settles_after_motion_once_still_for_the_dwell():
    settle = _settle()
    settle.observe(1, _pos(50, 10))
    settle.observe(2, _pos(50, 8.9))
    assert settle.observe(3, _pos(50, 8.9)) is ParkProgress.MOVING
    assert settle.observe(3.9, _pos(50, 8.9)) is ParkProgress.MOVING
    assert settle.observe(4, _pos(50, 8.9)) is ParkProgress.SETTLED


def test_slow_motion_over_the_dwell_is_not_settled():
    settle = _settle()
    settle.observe(1, _pos(50))
    for t in range(2, 30):
        assert settle.observe(t, _pos(50 - 0.5 * t)) is ParkProgress.MOVING


def test_motion_after_the_timeout_still_settles():
    settle = _settle()
    settle.observe(1, _pos(50))
    assert settle.observe(14, _pos(48)) is ParkProgress.MOVING
    assert settle.observe(20, _pos(0)) is ParkProgress.MOVING
    assert settle.observe(22, _pos(0)) is ParkProgress.SETTLED
