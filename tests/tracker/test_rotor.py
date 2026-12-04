"""Tests for rotator control."""

import asyncio

import pytest

from stams.config import DeadbandBand, DeviceConfig, TrackerConfig
from stams.drivers.health import DeviceState
from stams.drivers.rotator import AzEl
from stams.drivers.sim_radio import SimRadio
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


class StopFailsSim(ClockedSim):
    async def stop(self) -> None:
        raise OSError("link down")


@pytest.fixture(autouse=True)
def _reset_clock():
    CLOCK.now = 1000.0


def rotor_config() -> DeviceConfig:
    return DeviceConfig(
        name="rot", driver="sim", roles=["rotator"], az_offset_deg=2.0, el_offset_deg=-1.0
    )


@pytest.fixture
async def make_stack():
    supervisors: list[DeviceSupervisor] = []

    async def build(
        tracker: TrackerConfig | None = None, driver_cls: type = ClockedSim, **supervisor_kwargs
    ):
        config = rotor_config()
        supervisor = DeviceSupervisor(config, driver_cls, index=0, **supervisor_kwargs)
        supervisors.append(supervisor)
        await supervisor.start()
        return RotatorControl(supervisor, config, tracker or TrackerConfig()), supervisor

    yield build
    for supervisor in supervisors:
        await supervisor.stop()


@pytest.fixture
async def stack(make_stack):
    return await make_stack()


def target_of(supervisor) -> AzEl:
    return supervisor.device.target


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
    assert control.commanded == AzEl(azimuth_deg=448, elevation_deg=1)


async def test_commanded_is_the_reachable_target(stack):
    control, supervisor = stack
    await control.force(AzEl(azimuth_deg=449, elevation_deg=45))
    assert target_of(supervisor).azimuth_deg == 450
    assert control.commanded is not None
    assert control.commanded.azimuth_deg == 448
    CLOCK.advance(1000)
    readback = await control.readback()
    assert readback.azimuth_deg == control.commanded.azimuth_deg


async def test_deadband_suppresses_small_changes(stack):
    control, supervisor = stack
    assert await control.command(AzEl(azimuth_deg=100, elevation_deg=10), 10)
    sent = target_of(supervisor)
    assert not await control.command(AzEl(azimuth_deg=101.5, elevation_deg=10.5), 10)
    assert target_of(supervisor) == sent
    assert await control.command(AzEl(azimuth_deg=102.5, elevation_deg=10), 10)
    assert target_of(supervisor) == AzEl(azimuth_deg=104.5, elevation_deg=9)
    assert control.command_count == 2


async def test_targets_past_the_stop_are_sent_once(stack):
    control, supervisor = stack
    assert await control.command(AzEl(azimuth_deg=455, elevation_deg=10), 10)
    assert not await control.command(AzEl(azimuth_deg=460, elevation_deg=10), 10)
    assert control.command_count == 1
    assert target_of(supervisor).azimuth_deg == 450


async def test_one_axis_beyond_the_band_sends(stack):
    control, supervisor = stack
    await control.command(AzEl(azimuth_deg=100, elevation_deg=10), 10)
    assert await control.command(AzEl(azimuth_deg=100.5, elevation_deg=12.5), 10)
    assert target_of(supervisor) == AzEl(azimuth_deg=102.5, elevation_deg=11.5)
    assert control.command_count == 2


async def test_deadband_uses_elevation_band(make_stack):
    tracker = TrackerConfig(
        deadband_deg=2.0, deadband_bands=[DeadbandBand(min_elevation_deg=45, deadband_deg=1.0)]
    )
    control, supervisor = await make_stack(tracker)
    assert await control.command(AzEl(azimuth_deg=100, elevation_deg=60), 60)
    assert await control.command(AzEl(azimuth_deg=101.5, elevation_deg=60), 60)
    sent = target_of(supervisor)
    assert not await control.command(AzEl(azimuth_deg=102, elevation_deg=60), 60)
    assert not await control.command(AzEl(azimuth_deg=103.4, elevation_deg=60), 10)
    assert target_of(supervisor) == sent
    assert control.command_count == 2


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
    assert target_of(supervisor) == AzEl(azimuth_deg=0, elevation_deg=0)
    assert control.commanded == AzEl(azimuth_deg=-2, elevation_deg=1)


class UnknownHomeSim(ClockedSim):
    async def park(self) -> None:
        await self.set_position(AzEl(azimuth_deg=0, elevation_deg=0))


async def test_park_with_an_unknown_home_forgets_the_last_command(make_stack):
    control, supervisor = await make_stack(driver_cls=UnknownHomeSim)
    await control.force(AzEl(azimuth_deg=100, elevation_deg=10))
    await control.park()
    assert target_of(supervisor) == AzEl(azimuth_deg=0, elevation_deg=0)
    assert control.commanded is None


async def test_settled_compares_consecutive_readbacks_with_the_deadband(make_stack):
    bands = [DeadbandBand(min_elevation_deg=45, deadband_deg=5.0)]
    control, _ = await make_stack(TrackerConfig(deadband_deg=1.0, deadband_bands=bands))
    low, high = AzEl(azimuth_deg=10, elevation_deg=10), AzEl(azimuth_deg=10, elevation_deg=60)
    assert control.settled(low, low.model_copy(update={"azimuth_deg": 10.9}))
    assert not control.settled(low, low.model_copy(update={"azimuth_deg": 11}))
    assert not control.settled(low, low.model_copy(update={"elevation_deg": 9}))
    assert control.settled(high, high.model_copy(update={"azimuth_deg": 14.9}))
    assert not control.settled(high, high.model_copy(update={"elevation_deg": 65}))


async def test_command_after_stop_sends_even_within_the_old_deadband(stack):
    control, supervisor = stack
    await control.command(AzEl(azimuth_deg=100, elevation_deg=10), 10)
    await control.stop()
    assert control.commanded is None
    assert await control.command(AzEl(azimuth_deg=100.5, elevation_deg=10), 10)
    assert target_of(supervisor) == AzEl(azimuth_deg=102.5, elevation_deg=9)


async def test_fault_forgets_the_last_command(stack):
    control, _ = stack
    await control.command(AzEl(azimuth_deg=100, elevation_deg=10), 10)
    await control.fault("stalled")
    assert control.commanded is None


async def test_lower_stops_clamp_both_axes(stack):
    control, supervisor = stack
    await control.force(AzEl(azimuth_deg=-1, elevation_deg=-0.5))
    assert target_of(supervisor) == AzEl(azimuth_deg=1, elevation_deg=0)
    assert control.commanded == AzEl(azimuth_deg=-1, elevation_deg=1)


async def test_rejects_a_device_that_is_not_a_rotator():
    config = DeviceConfig(name="rig", driver="sim", roles=["rotator"])
    supervisor = DeviceSupervisor(config, SimRadio, index=0)
    with pytest.raises(TypeError, match="not a rotator"):
        RotatorControl(supervisor, config, TrackerConfig())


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


async def test_fault_forgets_the_last_command_when_the_device_stop_fails(make_stack):
    control, supervisor = await make_stack(driver_cls=StopFailsSim)
    await control.command(AzEl(azimuth_deg=100, elevation_deg=10), 10)
    await control.fault("x")
    assert control.commanded is None
    assert supervisor.health.state is DeviceState.FAULTED


async def test_command_after_fault_and_reconnect_sends_within_the_old_deadband(make_stack):
    reconnected = asyncio.Event()

    async def instant_sleep(_delay: float) -> None:
        await asyncio.sleep(0)

    control, supervisor = await make_stack(sleep=instant_sleep)
    await control.command(AzEl(azimuth_deg=100, elevation_deg=10), 10)
    supervisor.on_health(
        lambda _n, h: reconnected.set() if h.state is DeviceState.CONNECTED else None
    )
    await control.fault("stalled")
    await asyncio.wait_for(reconnected.wait(), timeout=1)
    assert await control.command(AzEl(azimuth_deg=100.5, elevation_deg=10), 10)
    assert target_of(supervisor) == AzEl(azimuth_deg=102.5, elevation_deg=9)
