"""Tests for the device supervisor."""

import asyncio
from typing import Any

import pytest
from pydantic import BaseModel

from stams.config import DeviceConfig
from stams.drivers.errors import CommandRejected, CommandUnsupported
from stams.drivers.gs232 import Gs232Rotator
from stams.drivers.health import DeviceHealth, DeviceState
from stams.drivers.sim_radio import SimRadio
from stams.errors import ConfigError
from stams.station.supervisor import DeviceSupervisor, DeviceUnavailable


class FakeSettings(BaseModel):
    failures: int = 0


class FakeDriver:
    settings_model = FakeSettings

    def __init__(self, name: str, settings: BaseModel) -> None:
        assert isinstance(settings, FakeSettings)
        self.name = name
        self.failures_left = settings.failures
        self.events: list[str] = []
        self.closed = 0

    async def connect(self) -> None:
        if self.failures_left > 0:
            self.failures_left -= 1
            raise OSError("link down")

    async def close(self) -> None:
        self.closed += 1

    async def work(self, tag: str) -> str:
        self.events.append(f"enter {tag}")
        for _ in range(3):
            await asyncio.sleep(0)
        self.events.append(f"exit {tag}")
        return tag


def driver_of(sup: DeviceSupervisor) -> Any:
    return sup.device


def make(failures: int = 0, **kwargs) -> DeviceSupervisor:
    config = DeviceConfig(name="dev", driver="fake", settings={"failures": failures})
    return DeviceSupervisor(config, FakeDriver, index=0, **kwargs)


@pytest.fixture
async def supervisor():
    sup = make()
    yield sup
    await sup.stop()


async def test_supervisor_connects_and_reports_connected(supervisor):
    assert supervisor.health.state is DeviceState.DISCONNECTED
    await supervisor.start()
    assert supervisor.health.state is DeviceState.CONNECTED


async def test_supervisor_serializes_calls(supervisor):
    await supervisor.start()
    results = await asyncio.gather(
        supervisor.call(lambda d: d.work("a")), supervisor.call(lambda d: d.work("b"))
    )
    assert results == ["a", "b"]
    assert driver_of(supervisor).events == ["enter a", "exit a", "enter b", "exit b"]


async def test_supervisor_faults_and_reconnects_with_backoff():
    delays: list[float] = []
    seen: list[DeviceState] = []
    connected = asyncio.Event()

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    def record(_name: str, health: DeviceHealth) -> None:
        seen.append(health.state)
        if health.state is DeviceState.CONNECTED:
            connected.set()

    sup = make(failures=3, sleep=fake_sleep)
    sup.on_health(record)
    await sup.start()
    assert sup.health.state is DeviceState.FAULTED
    assert sup.health.message == "link down"
    await asyncio.wait_for(connected.wait(), timeout=1)
    await sup.stop()
    assert delays == [1, 2, 5]
    assert DeviceState.FAULTED in seen
    assert seen.index(DeviceState.FAULTED) < seen.index(DeviceState.CONNECTED)


async def test_supervisor_backoff_repeats_last_value():
    delays: list[float] = []
    connected = asyncio.Event()

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    sup = make(failures=4, backoff_s=(1, 2), sleep=fake_sleep)
    sup.on_health(lambda _n, h: connected.set() if h.state is DeviceState.CONNECTED else None)
    await sup.start()
    await asyncio.wait_for(connected.wait(), timeout=1)
    await sup.stop()
    assert delays == [1, 2, 2, 2]


async def test_supervisor_call_failure_faults_and_reraises():
    connected = asyncio.Event()

    async def fake_sleep(_delay: float) -> None:
        await asyncio.sleep(0)

    async def boom(_device) -> None:
        raise ValueError("bad command")

    sup = make(sleep=fake_sleep)
    await sup.start()
    sup.on_health(lambda _n, h: connected.set() if h.state is DeviceState.CONNECTED else None)
    with pytest.raises(ValueError, match="bad command"):
        await sup.call(boom)
    assert sup.health.state is DeviceState.FAULTED
    await asyncio.wait_for(connected.wait(), timeout=1)
    assert driver_of(sup).closed == 1
    await sup.stop()


async def test_supervisor_refused_command_keeps_device_connected():
    async def refuse(_device) -> None:
        raise CommandRejected("frequency out of coverage")

    sup = make()
    await sup.start()
    with pytest.raises(CommandRejected, match="frequency out of coverage"):
        await sup.call(refuse)
    assert sup.health.state is DeviceState.CONNECTED
    assert driver_of(sup).closed == 0
    assert sup._reconnect_task is None
    assert await sup.call(lambda d: d.work("after")) == "after"
    await sup.stop()


async def test_supervisor_wraps_not_implemented_as_rejected_and_keeps_device_connected():
    async def unsupported(_device) -> None:
        raise NotImplementedError("subtone")

    sup = make()
    await sup.start()
    with pytest.raises(CommandUnsupported, match="dev: not supported") as caught:
        await sup.call(unsupported)
    assert isinstance(caught.value, CommandRejected)
    assert caught.value.field is None
    assert isinstance(caught.value.__cause__, NotImplementedError)
    assert sup.health.state is DeviceState.CONNECTED
    assert driver_of(sup).closed == 0
    assert sup._reconnect_task is None
    await sup.stop()


async def test_supervisor_call_when_not_connected_skips_driver():
    sup = make()
    called = False

    async def work(_device) -> None:
        nonlocal called
        called = True

    with pytest.raises(DeviceUnavailable, match="dev: device is disconnected"):
        await sup.call(work)
    assert not called


async def test_supervisor_stop_closes_connected_device_and_cancels_reconnect():
    async def never(_delay: float) -> None:
        await asyncio.Event().wait()

    sup = make(failures=1, sleep=never)
    await sup.start()
    await sup.stop()
    assert sup.health.state is DeviceState.DISCONNECTED
    ok = make()
    await ok.start()
    await ok.stop()
    assert driver_of(ok).closed == 1


def test_supervisor_rejects_invalid_settings():
    config = DeviceConfig(name="dev", driver="fake", settings={"failures": "many"})
    with pytest.raises(ConfigError) as info:
        DeviceSupervisor(config, FakeDriver, index=3)
    assert info.value.field == "devices[3].settings.failures"


def test_supervisor_names_the_home_field_outside_rotator_limits():
    config = DeviceConfig(
        name="rot",
        driver="gs232",
        roles=["rotator"],
        settings={"port": "/dev/null", "az_max_deg": 360, "home_az_deg": 400},
    )
    with pytest.raises(ConfigError) as info:
        DeviceSupervisor(config, Gs232Rotator, index=2)
    assert info.value.field == "devices[2].settings.home_az_deg"
    assert "360" in info.value.message


async def test_supervisor_builds_real_driver():
    sup = DeviceSupervisor(DeviceConfig(name="r", driver="sim"), SimRadio, index=0)
    await sup.start()
    assert sup.health.state is DeviceState.CONNECTED
    await sup.stop()


async def test_stop_during_call_does_not_reconnect():
    release = asyncio.Event()
    started = asyncio.Event()

    async def blocked(_device) -> None:
        started.set()
        await release.wait()
        raise OSError("link lost")

    sup = make()
    await sup.start()
    call = asyncio.create_task(sup.call(blocked))
    await started.wait()
    stopping = asyncio.create_task(sup.stop())
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(OSError, match="link lost"):
        await call
    await stopping
    assert sup.health.state is DeviceState.DISCONNECTED
    assert sup._reconnect_task is None
    await asyncio.sleep(0)
    assert sup.health.state is DeviceState.DISCONNECTED


async def test_raising_health_callback_does_not_break_supervisor():
    connected = asyncio.Event()

    async def fake_sleep(_delay: float) -> None:
        await asyncio.sleep(0)

    def bad(_name: str, _health: DeviceHealth) -> None:
        raise RuntimeError("subscriber bug")

    sup = make(failures=1, sleep=fake_sleep)
    sup.on_health(bad)
    sup.on_health(lambda _n, h: connected.set() if h.state is DeviceState.CONNECTED else None)
    await sup.start()
    await asyncio.wait_for(connected.wait(), timeout=1)
    await sup.stop()


async def test_stop_after_reconnect_task_failure_still_cleans_up(caplog):
    async def broken_sleep(_delay: float) -> None:
        raise RuntimeError("sleep broke")

    async def boom(_device) -> None:
        raise OSError("link lost")

    sup = make(sleep=broken_sleep)
    await sup.start()
    with pytest.raises(OSError, match="link lost"):
        await sup.call(boom)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    await sup.stop()
    assert sup.health.state is DeviceState.DISCONNECTED
    assert "reconnect task failed" in caplog.text


async def test_supervisor_fault_reconnects_with_backoff():
    delays: list[float] = []
    connected = asyncio.Event()

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    sup = make(sleep=fake_sleep)
    await sup.start()
    sup.on_health(lambda _n, h: connected.set() if h.state is DeviceState.CONNECTED else None)
    await sup.fault("stalled")
    assert sup.health.state is DeviceState.FAULTED
    assert sup.health.message == "stalled"
    assert driver_of(sup).closed == 1
    await asyncio.wait_for(connected.wait(), timeout=1)
    await sup.stop()
    assert delays == [1]


async def test_supervisor_fault_is_a_no_op_when_not_connected():
    sup = make()
    await sup.fault("stalled")
    assert sup.health.state is DeviceState.DISCONNECTED
    assert driver_of(sup).closed == 0


async def test_every_connect_gets_a_new_larger_connection_number():
    async def instant(_delay: float) -> None:
        return None

    first, second = make(sleep=instant), make(sleep=instant)
    reconnected = asyncio.Event()
    await first.start()
    await second.start()
    assert 0 < first.connection < second.connection
    connected = first.connection

    first.on_health(lambda _n, h: reconnected.set() if h.state is DeviceState.CONNECTED else None)
    await first.fault("power cycled")
    assert first.connection == connected
    await asyncio.wait_for(reconnected.wait(), timeout=1)
    assert first.connection > second.connection

    await first.stop()
    await second.stop()


async def test_connection_number_is_zero_before_the_first_connect():
    async def never(_delay: float) -> None:
        await asyncio.Event().wait()

    sup = make(failures=1, sleep=never)
    assert sup.connection == 0
    await sup.start()
    assert sup.health.state is DeviceState.FAULTED
    assert sup.connection == 0
    await sup.stop()
