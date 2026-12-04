"""Tests for rotator control."""

import pytest

from stams.config import DeadbandBand, DeviceConfig, TrackerConfig
from stams.drivers.health import DeviceState
from stams.drivers.rotator import AzEl
from stams.drivers.sim_rotator import SimRotator
from stams.drivers.sim_rotator import SimRotatorSettings as Settings
from stams.station.supervisor import DeviceSupervisor
from stams.tracker.rotor import RotatorControl


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


CLOCK = FakeClock()


class ClockedSim(SimRotator):
    def __init__(self, name: str, settings) -> None:
        super().__init__(name, settings, clock=CLOCK)


@pytest.fixture(autouse=True)
def _reset_clock():
    CLOCK.now = 1000.0


async def build(tracker: TrackerConfig | None = None, az=2.0, el=-1.0, sleep=None):
    config = DeviceConfig(
        name="rot", driver="sim", roles=["rotator"], az_offset_deg=az, el_offset_deg=el
    )
    kwargs = {} if sleep is None else {"sleep": sleep}
    supervisor = DeviceSupervisor(config, ClockedSim, index=0, **kwargs)
    await supervisor.start()
    control = RotatorControl(supervisor, config, tracker or TrackerConfig())
    return control, supervisor


@pytest.fixture
async def stack():
    control, supervisor = await build()
    yield control, supervisor
    await supervisor.stop()


def target_of(supervisor) -> AzEl:
    return supervisor.device._target


async def test_offsets_apply_out_and_in(stack):
    control, supervisor = stack
    await control.force(AzEl(azimuth_deg=100, elevation_deg=10))
    assert target_of(supervisor) == AzEl(azimuth_deg=102, elevation_deg=9)
    CLOCK.advance(1000)
    assert await control.readback() == AzEl(azimuth_deg=100, elevation_deg=10)
    assert control.commanded == AzEl(azimuth_deg=100, elevation_deg=10)


async def test_offset_cannot_push_past_the_stop(stack):
    control, supervisor = stack
    await control.force(AzEl(azimuth_deg=449, elevation_deg=0))
    assert target_of(supervisor).azimuth_deg == 450
    assert target_of(supervisor).elevation_deg == 0
    assert control.commanded == AzEl(azimuth_deg=449, elevation_deg=0)


async def test_deadband_suppresses_small_changes(stack):
    control, _ = stack
    assert await control.command(AzEl(azimuth_deg=100, elevation_deg=10), 10)
    assert not await control.command(AzEl(azimuth_deg=101.5, elevation_deg=10.5), 10)
    assert await control.command(AzEl(azimuth_deg=102.5, elevation_deg=10), 10)
    assert control.command_count == 2


async def test_deadband_uses_elevation_band():
    tracker = TrackerConfig(
        deadband_deg=2.0, deadband_bands=[DeadbandBand(min_elevation_deg=45, deadband_deg=1.0)]
    )
    control, supervisor = await build(tracker)
    assert await control.command(AzEl(azimuth_deg=100, elevation_deg=60), 60)
    assert await control.command(AzEl(azimuth_deg=101.5, elevation_deg=60), 60)
    assert not await control.command(AzEl(azimuth_deg=102, elevation_deg=60), 60)
    assert not await control.command(AzEl(azimuth_deg=103.4, elevation_deg=60), 10)
    assert control.command_count == 2
    await supervisor.stop()


async def test_force_ignores_deadband(stack):
    control, _ = stack
    await control.force(AzEl(azimuth_deg=100, elevation_deg=10))
    await control.force(AzEl(azimuth_deg=100, elevation_deg=10))
    assert control.command_count == 2


async def test_stop_holds_position_and_park_drives_home(stack):
    control, supervisor = stack
    await control.force(AzEl(azimuth_deg=100, elevation_deg=10))
    CLOCK.advance(5)
    await control.stop()
    CLOCK.advance(100)
    assert (await control.readback()).azimuth_deg == pytest.approx(30 - 2)
    await control.park()
    CLOCK.advance(1000)
    assert target_of(supervisor) == AzEl(azimuth_deg=0, elevation_deg=0)


async def test_name_and_caps(stack):
    control, _ = stack
    assert control.name == "rot"
    assert control.caps.az_max_deg == Settings().az_max_deg


async def test_fault_stops_rotator_and_faults_supervisor(stack):
    control, supervisor = stack
    await control.force(AzEl(azimuth_deg=100, elevation_deg=10))
    CLOCK.advance(5)
    await control.fault("stalled")
    assert supervisor.health.state is DeviceState.FAULTED
    assert supervisor.health.message == "stalled"
    assert target_of(supervisor).azimuth_deg == pytest.approx(30)
