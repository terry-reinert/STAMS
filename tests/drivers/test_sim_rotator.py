"""Tests for the simulated rotator."""

import pytest

from stams.drivers.health import DeviceState
from stams.drivers.rotator import AzEl, Rotator
from stams.drivers.sim_rotator import SimRotator, SimRotatorSettings


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
async def rotator(clock):
    sim = SimRotator("rot", SimRotatorSettings(), clock=clock)
    await sim.connect()
    return sim


def test_sim_rotator_satisfies_protocol():
    assert isinstance(SimRotator("rot", SimRotatorSettings()), Rotator)


async def test_sim_rotator_moves_at_slew_rate(rotator, clock):
    await rotator.set_position(AzEl(azimuth_deg=90, elevation_deg=0))
    clock.now += 10
    pos = await rotator.get_position()
    assert pos.azimuth_deg == pytest.approx(60)
    clock.now += 100
    assert (await rotator.get_position()).azimuth_deg == pytest.approx(90)


async def test_sim_rotator_axes_move_independently(rotator, clock):
    await rotator.set_position(AzEl(azimuth_deg=90, elevation_deg=3))
    clock.now += 1
    pos = await rotator.get_position()
    assert pos.azimuth_deg == pytest.approx(6)
    assert pos.elevation_deg == pytest.approx(3)
    clock.now += 1
    assert (await rotator.get_position()).elevation_deg == pytest.approx(3)


async def test_sim_rotator_clamps_to_limits(rotator, clock):
    await rotator.set_position(AzEl(azimuth_deg=500, elevation_deg=-20))
    clock.now += 1000
    pos = await rotator.get_position()
    assert pos.azimuth_deg == pytest.approx(450)
    assert pos.elevation_deg == pytest.approx(0)


async def test_sim_rotator_jam_stops_motion(rotator, clock):
    await rotator.set_position(AzEl(azimuth_deg=90, elevation_deg=0))
    clock.now += 5
    await rotator.get_position()
    rotator.jam()
    clock.now += 50
    assert (await rotator.get_position()).azimuth_deg == pytest.approx(30)
    await rotator.set_position(AzEl(azimuth_deg=0, elevation_deg=0))
    clock.now += 1
    assert (await rotator.get_position()).azimuth_deg == pytest.approx(24)


async def test_sim_rotator_stop_holds_position(rotator, clock):
    await rotator.set_position(AzEl(azimuth_deg=90, elevation_deg=0))
    clock.now += 5
    await rotator.stop()
    clock.now += 50
    assert (await rotator.get_position()).azimuth_deg == pytest.approx(30)


async def test_sim_rotator_park_goes_home(rotator, clock):
    await rotator.set_position(AzEl(azimuth_deg=60, elevation_deg=30))
    clock.now += 100
    assert await rotator.park() == AzEl(azimuth_deg=0, elevation_deg=0)
    clock.now += 100
    pos = await rotator.get_position()
    assert (pos.azimuth_deg, pos.elevation_deg) == (0, 0)


async def test_sim_rotator_health_reports_position(rotator, clock):
    assert rotator.health().state is DeviceState.CONNECTED
    await rotator.set_position(AzEl(azimuth_deg=123.4, elevation_deg=45.6))
    clock.now += 100
    await rotator.get_position()
    assert rotator.health().last_value == "az=123.4 el=45.6"


async def test_sim_rotator_not_connected(clock):
    sim = SimRotator("rot", SimRotatorSettings(), clock=clock)
    assert sim.health().state is DeviceState.DISCONNECTED
    with pytest.raises(RuntimeError, match="not connected"):
        await sim.get_position()


def test_sim_rotator_settings_reject_zero_slew():
    with pytest.raises(ValueError, match="slew_deg_s"):
        SimRotatorSettings(slew_deg_s=0)


async def test_sim_rotator_backward_clock_does_not_double_count(rotator, clock):
    await rotator.set_position(AzEl(azimuth_deg=90, elevation_deg=0))
    clock.now = 1000.0
    clock.now = 990.0
    assert (await rotator.get_position()).azimuth_deg == pytest.approx(0)
    clock.now = 1000.0
    assert (await rotator.get_position()).azimuth_deg == pytest.approx(0)


async def test_sim_rotator_target_reports_last_commanded_position(rotator):
    await rotator.set_position(AzEl(azimuth_deg=500, elevation_deg=20))
    assert rotator.target == AzEl(azimuth_deg=450, elevation_deg=20)
