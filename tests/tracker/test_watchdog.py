"""Tests for the stall watchdog."""

from stams.config import TrackerConfig
from stams.drivers.rotator import AzEl
from stams.tracker.watchdog import StallWatchdog


def _dog() -> StallWatchdog:
    return StallWatchdog(stall_deg=5, stall_min_motion_deg=1, stall_seconds=15)


def _pos(az: float, el: float = 0.0) -> AzEl:
    return AzEl(azimuth_deg=az, elevation_deg=el)


def test_long_move_with_progress_never_trips():
    dog = _dog()
    for t in range(0, 120):
        assert not dog.observe(t, _pos(450), _pos(min(6 * t, 450)))
    assert dog.reason is None


def test_no_motion_trips_after_stall_seconds():
    dog = _dog()
    stuck = _pos(100)
    assert not any(dog.observe(t, _pos(200), stuck) for t in range(15))
    assert dog.observe(15, _pos(200), stuck)
    assert dog.reason == "no progress toward az 200.0 el 0.0 for 15 s"


def test_tripped_stays_tripped_even_when_readback_arrives():
    dog = _dog()
    for t in range(16):
        dog.observe(t, _pos(200), _pos(100))
    assert dog.observe(20, _pos(200), _pos(200))
    assert dog.reason is not None


def test_within_stall_deg_clears_the_window():
    dog = _dog()
    for t in range(10):
        assert not dog.observe(t, _pos(200), _pos(100))
    assert not dog.observe(10, _pos(200), _pos(197))
    for t in range(11, 25):
        assert not dog.observe(t, _pos(200), _pos(100))
    assert dog.observe(26, _pos(200), _pos(100))


def test_small_motion_inside_window_still_trips_but_large_does_not():
    slow = _dog()
    assert not any(slow.observe(t, _pos(200), _pos(100 + 0.05 * t)) for t in range(15))
    assert slow.observe(15, _pos(200), _pos(100.75))
    moving = _dog()
    assert not any(moving.observe(t, _pos(200), _pos(100 + 0.2 * t)) for t in range(40))


def test_old_samples_leave_the_window():
    dog = _dog()
    for t in range(10):
        dog.observe(t, _pos(200), _pos(100 + 10 * t))
    stuck = _pos(150)
    assert not any(dog.observe(t, _pos(200), stuck) for t in range(10, 24))
    assert dog.observe(25, _pos(200), stuck)


def test_elevation_stuck_while_azimuth_moves_does_not_trip():
    dog = _dog()
    for t in range(60):
        assert not dog.observe(t, _pos(300, 80), _pos(3 * t, 10))


def test_both_axes_stuck_trips():
    dog = _dog()
    for t in range(15):
        dog.observe(t, _pos(100, 80), _pos(100, 10))
    assert dog.observe(15, _pos(100, 80), _pos(100, 10))
    assert dog.reason == "no progress toward az 100.0 el 80.0 for 15 s"


def test_azimuth_stuck_while_elevation_moves_does_not_trip():
    dog = _dog()
    for t in range(60):
        assert not dog.observe(t, _pos(100, 80), _pos(100, 1.0 * t))


def test_moving_target_trips_with_the_latest_commanded_position():
    dog = _dog()
    for t in range(15):
        assert not dog.observe(t, _pos(200 + t), _pos(100))
    assert dog.observe(15, _pos(215), _pos(100))
    assert dog.reason == "no progress toward az 215.0 el 0.0 for 15 s"


def test_sparse_samples_trip_when_the_span_is_reached():
    dog = _dog()
    assert not dog.observe(0, _pos(200), _pos(100))
    assert not dog.observe(10, _pos(200), _pos(100))
    assert dog.observe(20, _pos(200), _pos(100))


def test_azimuth_close_but_elevation_far_is_not_arrived():
    dog = _dog()
    for t in range(15):
        dog.observe(t, _pos(100, 80), _pos(101, 10))
    assert dog.observe(15, _pos(100, 80), _pos(101, 10))


def test_readback_failures_trip_after_stall_seconds_and_success_clears():
    dog = _dog()
    assert not dog.readback_failed(0)
    assert not dog.readback_failed(14)
    assert dog.readback_failed(15)
    assert dog.reason == "readback failed for 15 s"

    other = _dog()
    assert not other.readback_failed(0)
    assert not other.readback_failed(10)
    assert not other.observe(11, _pos(100), _pos(100))
    assert not other.readback_failed(20)
    assert not other.readback_failed(34)
    assert other.readback_failed(35)


def test_reset_rearms():
    dog = _dog()
    for t in range(16):
        dog.observe(t, _pos(200), _pos(100))
    assert dog.reason is not None
    dog.reset()
    assert dog.reason is None
    assert not dog.observe(100, _pos(200), _pos(100))
    assert not dog.readback_failed(101)
    assert dog.observe(115, _pos(200), _pos(100))


def test_fractional_stall_seconds_formats_without_rounding_away():
    dog = StallWatchdog(stall_deg=5, stall_min_motion_deg=1, stall_seconds=2.5)
    assert dog.readback_failed(0) is False
    assert dog.readback_failed(2.5)
    assert dog.reason == "readback failed for 2.5 s"


def test_from_config_uses_the_tracker_stall_thresholds():
    config = TrackerConfig(stall_deg=3.0, stall_min_motion_deg=0.5, stall_seconds=4.0)
    watchdog = StallWatchdog.from_config(config)
    commanded = AzEl(azimuth_deg=100, elevation_deg=0)
    stuck = AzEl(azimuth_deg=96, elevation_deg=0)
    assert not watchdog.observe(0.0, commanded, stuck)
    assert not watchdog.observe(3.9, commanded, AzEl(azimuth_deg=96.4, elevation_deg=0))
    assert watchdog.observe(4.0, commanded, AzEl(azimuth_deg=96.4, elevation_deg=0))
    assert watchdog.reason == "no progress toward az 100.0 el 0.0 for 4 s"
    assert not StallWatchdog.from_config(config).observe(
        0.0, commanded, AzEl(azimuth_deg=97.5, elevation_deg=0)
    )


def test_arrived_is_within_stall_deg_on_both_axes():
    dog = _dog()
    assert dog.arrived(_pos(0), _pos(5, -5))
    assert not dog.arrived(_pos(0), _pos(5.1))
    assert not dog.arrived(_pos(0), _pos(0, 5.1))
