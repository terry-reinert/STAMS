"""Tests for the pass tracker state machine."""

import asyncio
import sqlite3
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from stams.api.events import EventHub
from stams.catalog.models import ElementSet, Satellite
from stams.catalog.omm import parse_omm_csv
from stams.config import DeviceConfig, Location, SatelliteConfig, SchedulerConfig, Settings
from stams.db import open_db
from stams.drivers.errors import CommandRejected
from stams.drivers.health import DeviceState
from stams.drivers.radio import Role
from stams.drivers.rotator import AzEl
from stams.drivers.sim_rotator import SimRotator
from stams.predict.observer import LocationUnset, Observer
from stams.predict.passes import Pass, find_passes
from stams.predict.propagate import look_at, satellite_from_elements
from stams.station.station import Station
from stams.tracker import track as track_module
from stams.tracker.history import PassHistory
from stams.tracker.path import PathMode
from stams.tracker.tracker import TrackBusy, Tracker, TrackState, TrackStatus

FIXTURE = Path(__file__).parent.parent / "fixtures" / "celestrak_amateur_sample.csv"
STATION = Location(name="Boulder", latitude=40.015, longitude=-105.27, elevation_m=1655.0)
FETCHED = datetime(2026, 12, 1, 20, 0, tzinfo=UTC)
ROTOR = "rotor"
LEAD = timedelta(seconds=120)
SECOND = timedelta(seconds=1)


class FakeClock:
    """UTC time and a monotonic clock that advance together."""

    def __init__(self, start: datetime) -> None:
        self._origin = start
        self._now = start

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return 1000.0 + (self._now - self._origin).total_seconds()

    def set(self, when: datetime) -> None:
        assert when >= self._now, "the fake clock never runs backwards"
        self._now = when

    def advance(self, seconds: float) -> None:
        self.set(self._now + timedelta(seconds=seconds))


class Events:
    """Collects every event a hub publishes."""

    def __init__(self, hub: EventHub) -> None:
        self._queue = hub.subscribe()
        self._seen: list[dict[str, Any]] = []

    def drain(self) -> list[dict[str, Any]]:
        while not self._queue.empty():
            self._seen.append(self._queue.get_nowait())
        return self._seen

    def __iter__(self):
        return iter(self.drain())

    def of(self, kind: str) -> list[dict[str, Any]]:
        return [e for e in self.drain() if e["type"] == kind]

    async def until(self, state: TrackState) -> None:
        """Wait for a ``track.state`` event entering ``state``, failing after 5 s."""
        async with asyncio.timeout(5):
            while not any(e["data"]["state"] == state.value for e in self.of("track.state")):
                self._seen.append(await self._queue.get())


async def never(_: float) -> None:
    await asyncio.Event().wait()


@pytest.fixture
def elements() -> ElementSet:
    parsed, _ = parse_omm_csv(FIXTURE.read_text(), "fixture", FETCHED)
    return next(e for e in parsed if e.norad_id == 25544)


@pytest.fixture
def observer() -> Observer:
    return Observer.from_location(STATION)


def make_satellite(elements: ElementSet, overrides: dict[Role, str] | None = None) -> Satellite:
    return Satellite(
        norad_id=25544,
        name="ISS (ZARYA)",
        elements=elements,
        transponders=[],
        config=SatelliteConfig(norad_id=25544, device_overrides=overrides or {}),
    )


@pytest.fixture
def satellite(elements) -> Satellite:
    return make_satellite(elements)


@pytest.fixture
def passes(observer, satellite) -> list[Pass]:
    assert satellite.elements is not None
    return find_passes(observer, satellite, satellite.elements.epoch, timedelta(days=1), 0)


@pytest.fixture
def p(passes) -> Pass:
    """A low pass from 183 to 74 degrees azimuth that never crosses north."""
    low = passes[0]
    assert low.max_elevation_deg < 15
    assert 170 < low.aos_azimuth_deg < 190
    return low


@pytest.fixture
def clock(p) -> FakeClock:
    return FakeClock(p.aos - timedelta(minutes=10))


def clocked(clock: FakeClock, base: Any = SimRotator) -> type[SimRotator]:
    class ClockedSim(base):
        def __init__(self, name: str, settings) -> None:
            super().__init__(name, settings, clock=clock.monotonic)

    return ClockedSim


class Flaky(SimRotator):
    """A sim rotator whose next operations fail with a chosen exception."""

    fail_get: Exception | None = None
    fail_set: Exception | None = None

    async def get_position(self) -> AzEl:
        if self.fail_get is not None:
            raise self.fail_get
        return await super().get_position()

    async def set_position(self, target: AzEl) -> None:
        if self.fail_set is not None:
            raise self.fail_set
        await super().set_position(target)


class Gated(SimRotator):
    """A sim rotator whose readback waits for ``gate`` once it is set."""

    gate: asyncio.Event | None = None
    entered = asyncio.Event()

    async def get_position(self) -> AzEl:
        if self.gate is not None:
            self.entered.set()
            await self.gate.wait()
        return await super().get_position()


class Garbled(SimRotator):
    """A sim rotator that answers a position query with nothing."""

    async def get_position(self) -> Any:
        return None


def make_settings(*, rotator: bool = True, park_at_los: bool = True, tick_hz: float = 1.0):
    devices = [DeviceConfig(name=ROTOR, driver="sim", roles=[Role.ROTATOR])] if rotator else []
    return Settings(
        devices=devices,
        scheduler=SchedulerConfig(park_at_los=park_at_los),
        tick_rate_hz=tick_hz,
    )


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def driver_cls() -> type[SimRotator]:
    return SimRotator


@dataclass
class Rig:
    """A tracker wired to a started station, a pass history, and an event hub."""

    clock: FakeClock
    observer: Observer
    settings: Settings
    station: Station
    history: PassHistory
    hub: EventHub
    events: Events
    trackers: list[Tracker] = field(default_factory=list)

    def make(
        self,
        *,
        sleep: Callable[[float], Awaitable[None]] = never,
        located: bool = True,
    ) -> Tracker:
        observer = self.observer if located else None
        tracker = Tracker(
            observer=lambda: observer,
            station=self.station,
            events=self.hub,
            history=self.history,
            settings=lambda: self.settings,
            now=self.clock.now,
            monotonic=self.clock.monotonic,
            sleep=sleep,
        )
        self.trackers.append(tracker)
        return tracker

    @property
    def tracker(self) -> Tracker:
        return self.trackers[0] if self.trackers else self.make()

    @property
    def sim(self) -> SimRotator:
        device = self.station.supervisor(ROTOR).device
        assert isinstance(device, SimRotator)
        return device

    async def to_prepositioning(self, satellite: Satellite, p: Pass) -> None:
        await self.tracker.start(satellite, p)
        self.clock.set(p.aos - LEAD)
        await self.tracker.tick()
        assert self.tracker.status.state is TrackState.PREPOSITIONING

    async def tick(self) -> None:
        """Tick once, collecting events so a long pass cannot fill the subscriber queue."""
        await self.tracker.tick()
        self.events.drain()

    async def tick_every_second(self, seconds: int) -> None:
        for _ in range(seconds):
            self.clock.advance(1)
            await self.tick()


@pytest.fixture
async def rig(settings, driver_cls, clock, observer, tmp_path: Path) -> AsyncIterator[Rig]:
    station = Station(lambda: settings, {}, {"sim": clocked(clock, driver_cls)})
    await station.start()
    db = await open_db(tmp_path / "stams.db")
    hub = EventHub()
    built = Rig(clock, observer, settings, station, PassHistory(db), hub, Events(hub))
    try:
        yield built
    finally:
        for tracker in built.trackers:
            await tracker.stop()
        await station.stop()
        await db.close()


async def test_full_pass_prepositions_tracks_and_parks(rig, satellite, p):
    tracker, clock, sim, events = rig.tracker, rig.clock, rig.sim, rig.events
    status = await tracker.start(satellite, p)
    assert status.state is TrackState.ARMED
    assert status.rotator == ROTOR
    assert status.path_mode is PathMode.NORMAL
    assert status.crosses_stop is False

    clock.set(p.aos - timedelta(seconds=120))
    await tracker.tick()
    assert tracker.status.state is TrackState.PREPOSITIONING
    assert sim.target.elevation_deg == 0
    assert sim.target.azimuth_deg == pytest.approx(p.aos_azimuth_deg)

    clock.set(p.aos)
    await tracker.tick()
    assert tracker.status.state is TrackState.TRACKING

    assert satellite.elements is not None
    sat = satellite_from_elements(satellite.elements)
    while clock.now() + SECOND < p.los:
        clock.advance(1)
        await rig.tick()
        current = tracker.status
        assert current.state is TrackState.TRACKING
        assert current.look == look_at(rig.observer, sat, clock.now())
        assert current.commanded is not None
        assert abs(current.commanded.azimuth_deg - current.look.azimuth_deg) <= 2.0
        assert current.readback is not None
    assert 10 < tracker.status.command_count < (p.los - p.aos).total_seconds() / 2

    clock.set(p.los)
    await tracker.tick()
    assert tracker.status.state is TrackState.PARKING
    await tracker.tick()
    assert tracker.status.state is TrackState.DONE and tracker.status.reason == "parked"
    assert sim.target == AzEl(azimuth_deg=0, elevation_deg=0)

    assert [e["type"] for e in events][:2] == ["track.state", "track.state"]
    states = [e["data"]["state"] for e in events.of("track.state")]
    assert states == ["armed", "prepositioning", "tracking", "parking", "done"]
    assert events.of("track.tick")[-1]["data"] == tracker.status.model_dump(mode="json")
    record = (await rig.history.recent())[0]
    assert record.outcome == "completed"
    assert record.outcome_reason == "parked"
    assert record.command_count == tracker.status.command_count
    assert record.devices == {"rotator": ROTOR}
    assert record.id == tracker.status.pass_id


async def test_armed_waits_for_the_lead_time(rig, satellite, p):
    await rig.tracker.start(satellite, p)
    rig.clock.set(p.aos - LEAD - SECOND)
    await rig.tracker.tick()
    assert rig.tracker.status.state is TrackState.ARMED
    assert rig.tracker.status.command_count == 0
    assert rig.sim.target == AzEl(azimuth_deg=0, elevation_deg=0)


async def test_ticks_are_published_only_once_the_rotator_has_work(rig, satellite, p):
    await rig.tracker.start(satellite, p)
    await rig.tracker.tick()
    await rig.tracker.tick()
    assert rig.events.of("track.tick") == []
    assert [e["data"]["state"] for e in rig.events.of("track.state")] == ["armed"]

    rig.clock.set(p.aos - LEAD)
    await rig.tracker.tick()
    await rig.tracker.tick()
    ticks = rig.events.of("track.tick")
    assert [t["data"]["state"] for t in ticks] == ["prepositioning", "prepositioning"]
    assert ticks[0]["data"]["norad_id"] == 25544


async def test_overlap_pass_commands_past_north(rig, satellite, passes):
    tracker, clock = rig.tracker, rig.clock
    overlap = passes[2]
    await tracker.start(satellite, overlap)
    assert tracker.status.path_mode is PathMode.OVERLAP
    clock.set(overlap.aos)
    await tracker.tick()
    await tracker.tick()
    assert tracker.status.state is TrackState.TRACKING
    while clock.now() + SECOND < overlap.los:
        await rig.tick_every_second(1)
    assert tracker.status.state is TrackState.TRACKING
    assert tracker.status.commanded is not None
    assert tracker.status.commanded.azimuth_deg > 360
    assert rig.sim.target.azimuth_deg > 360


async def test_jammed_rotator_trips_watchdog_and_aborts(rig, satellite, p):
    tracker = rig.tracker
    await rig.to_prepositioning(satellite, p)
    rig.sim.jam()
    await rig.tick_every_second(14)
    assert tracker.status.state is TrackState.PREPOSITIONING
    await rig.tick_every_second(2)

    assert tracker.status.state is TrackState.ABORTED
    assert tracker.status.reason is not None
    assert "no progress" in tracker.status.reason
    assert rig.station.supervisor(ROTOR).health.state is DeviceState.FAULTED
    assert [a["data"] for a in rig.events.of("track.alert")] == [
        {"reason": tracker.status.reason, "rotator": ROTOR, "norad_id": 25544}
    ]
    record = (await rig.history.recent())[0]
    assert (record.outcome, record.outcome_reason) == ("aborted", tracker.status.reason)


async def test_start_while_active_raises_track_busy(rig, satellite, p, passes):
    await rig.tracker.start(satellite, p)
    with pytest.raises(TrackBusy, match="a track is already running"):
        await rig.tracker.start(satellite, passes[1])
    with pytest.raises(TrackBusy):
        await rig.tracker.preposition(satellite, passes[1])
    assert rig.tracker.status.aos == p.aos
    assert len(await rig.history.recent()) == 1


async def test_start_after_a_finished_track_is_allowed(rig, satellite, p, passes):
    await rig.tracker.start(satellite, p)
    await rig.tracker.stop()
    status = await rig.tracker.start(satellite, passes[1])
    assert status.state is TrackState.ARMED
    assert status.aos == passes[1].aos
    assert status.reason is None
    assert status.command_count == 0


async def test_start_without_location_raises(rig, satellite, p):
    tracker = rig.make(located=False)
    with pytest.raises(LocationUnset):
        await tracker.start(satellite, p)
    assert tracker.status.state is TrackState.IDLE
    assert await rig.history.recent() == []


async def test_stop_aborts_and_records_reason(rig, satellite, p):
    tracker, sim, events = rig.tracker, rig.sim, rig.events
    await rig.to_prepositioning(satellite, p)
    rig.clock.advance(5)
    await tracker.stop()

    assert tracker.status.state is TrackState.ABORTED
    assert tracker.status.reason == "stopped by operator"
    assert sim.target == await sim.get_position()
    assert sim.target.azimuth_deg == pytest.approx(30)
    record = (await rig.history.recent())[0]
    assert (record.outcome, record.outcome_reason) == ("aborted", "stopped by operator")
    assert events.of("track.state")[-1]["data"]["state"] == "aborted"

    await tracker.stop("again")
    assert tracker.status.reason == "stopped by operator"
    assert len(events.of("track.state")) == 3


async def test_stop_when_idle_does_nothing(rig):
    await rig.tracker.stop()
    assert rig.tracker.status.state is TrackState.IDLE
    assert list(rig.events) == []


@pytest.mark.parametrize("settings", [make_settings(park_at_los=False)])
async def test_hold_at_los_when_park_disabled(rig, satellite, p):
    tracker, clock = rig.tracker, rig.clock
    await tracker.start(satellite, p)
    clock.set(p.los - SECOND)
    await tracker.tick()
    await tracker.tick()
    assert tracker.status.state is TrackState.TRACKING
    held = rig.sim.target
    clock.set(p.los)
    await tracker.tick()
    assert tracker.status.state is TrackState.DONE
    assert tracker.status.reason == "held at LOS"
    assert rig.sim.target == held
    assert (await rig.history.recent())[0].outcome == "completed"


@pytest.mark.parametrize("settings", [make_settings(rotator=False)])
async def test_pass_without_rotator_runs_state_machine(rig, satellite, p):
    tracker, clock = rig.tracker, rig.clock
    status = await tracker.start(satellite, p)
    assert (status.rotator, status.path_mode, status.crosses_stop) == (None, None, False)
    clock.set(p.aos - LEAD)
    await tracker.tick()
    clock.set(p.aos + timedelta(minutes=2))
    await tracker.tick()
    await tracker.tick()
    assert tracker.status.state is TrackState.TRACKING
    assert tracker.status.look is not None
    assert tracker.status.commanded is None
    clock.set(p.los)
    await tracker.tick()
    assert tracker.status.state is TrackState.DONE
    assert tracker.status.reason == "pass complete"
    states = [e["data"]["state"] for e in rig.events.of("track.state")]
    assert states == ["armed", "prepositioning", "tracking", "done"]
    record = (await rig.history.recent())[0]
    assert (record.devices, record.outcome, record.command_count) == ({}, "completed", 0)


async def test_armed_past_los_aborts_as_pass_over(rig, satellite, p):
    await rig.tracker.start(satellite, p)
    rig.clock.set(p.los)
    await rig.tracker.tick()
    assert rig.tracker.status.state is TrackState.ABORTED
    assert rig.tracker.status.reason == "pass over"
    assert rig.tracker.status.command_count == 0
    assert (await rig.history.recent())[0].outcome == "aborted"


@pytest.mark.parametrize("driver_cls", [Flaky])
async def test_readback_failures_abort_after_stall_seconds(rig, satellite, p):
    tracker, sim = rig.tracker, rig.sim
    await rig.to_prepositioning(satellite, p)
    assert isinstance(sim, Flaky)
    sim.fail_get = OSError("serial line dropped")
    await rig.tick_every_second(15)
    assert tracker.status.state is TrackState.PREPOSITIONING
    await rig.tick_every_second(1)

    assert tracker.status.state is TrackState.ABORTED
    assert tracker.status.reason == "readback failed for 15 s"
    assert rig.station.supervisor(ROTOR).health.state is DeviceState.FAULTED
    assert [a["data"]["reason"] for a in rig.events.of("track.alert")] == [tracker.status.reason]
    assert (await rig.history.recent())[0].outcome_reason == "readback failed for 15 s"


@pytest.mark.parametrize("driver_cls", [Flaky])
async def test_failed_preposition_command_is_retried(rig, satellite, p):
    sim = rig.sim
    assert isinstance(sim, Flaky)
    sim.fail_set = TimeoutError("no answer")
    await rig.to_prepositioning(satellite, p)
    assert rig.tracker.status.command_count == 0
    sim.fail_set = None
    await rig.station.supervisor(ROTOR).start()
    await rig.tick_every_second(1)
    assert rig.tracker.status.command_count == 1
    assert sim.target.azimuth_deg == pytest.approx(p.aos_azimuth_deg)


@pytest.mark.parametrize("driver_cls", [Flaky])
async def test_rejected_command_aborts_with_its_message(rig, satellite, p):
    sim = rig.sim
    assert isinstance(sim, Flaky)
    sim.fail_set = CommandRejected("azimuth out of range")
    await rig.tracker.start(satellite, p)
    rig.clock.set(p.aos - LEAD)
    await rig.tracker.tick()
    assert rig.tracker.status.state is TrackState.ABORTED
    assert rig.tracker.status.reason == "azimuth out of range"
    assert (await rig.history.recent())[0].outcome_reason == "azimuth out of range"


async def test_preposition_points_at_aos_azimuth(rig, satellite, p):
    target = await rig.tracker.preposition(satellite, p)
    assert target == AzEl(azimuth_deg=p.aos_azimuth_deg, elevation_deg=0)
    assert rig.sim.target == target
    assert rig.tracker.status.state is TrackState.IDLE
    assert await rig.history.recent() == []


async def test_preposition_uses_the_flipped_frame(rig, satellite, passes):
    flip = passes[1]
    target = await rig.tracker.preposition(satellite, flip)
    assert target.azimuth_deg == pytest.approx((flip.aos_azimuth_deg + 180) % 360)
    assert target.elevation_deg == 180


@pytest.mark.parametrize("settings", [make_settings(rotator=False)])
async def test_preposition_without_rotator_is_rejected(rig, satellite, p):
    with pytest.raises(CommandRejected, match="no rotator for satellite") as caught:
        await rig.tracker.preposition(satellite, p)
    assert caught.value.field == "body.norad_id"


async def test_preposition_without_location_raises(rig, satellite, p):
    with pytest.raises(LocationUnset):
        await rig.make(located=False).preposition(satellite, p)


@pytest.mark.parametrize("settings", [make_settings(tick_hz=2.0)])
async def test_run_sleeps_at_tick_rate(rig, satellite, p):
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)
        if len(slept) == 2:
            rig.clock.set(p.los)
        await asyncio.sleep(0)

    tracker = rig.make(sleep=fake_sleep)
    await tracker.start(satellite, p)
    await rig.events.until(TrackState.ABORTED)
    await tracker.stop()

    assert slept == [0.5, 0.5]
    assert rig.events.of("track.tick") == []
    assert tracker.status.reason == "pass over"


class Broken(SimRotator):
    async def get_position(self) -> AzEl:
        raise RuntimeError("driver bug")


@pytest.mark.parametrize("driver_cls", [Broken])
async def test_unexpected_error_aborts_run_and_is_logged(rig, satellite, p, caplog):
    async def fake_sleep(_: float) -> None:
        rig.clock.set(max(rig.clock.now(), p.aos - LEAD))
        await asyncio.sleep(0)

    tracker = rig.make(sleep=fake_sleep)
    await tracker.start(satellite, p)
    await rig.events.until(TrackState.ABORTED)
    await tracker.stop()

    assert tracker.status.reason == "driver bug"
    assert (await rig.history.recent())[0].outcome_reason == "driver bug"
    assert "track run failed" in caplog.text
    assert "driver bug" in caplog.text


async def test_status_dump_is_json(rig):
    status = TrackStatus(
        state=TrackState.TRACKING,
        norad_id=25544,
        name="ISS",
        aos=FETCHED,
        los=FETCHED,
        max_elevation_deg=11.0,
        rotator=ROTOR,
        path_mode=PathMode.FLIP,
        crosses_stop=False,
        commanded=AzEl(azimuth_deg=1, elevation_deg=2),
        readback=AzEl(azimuth_deg=1, elevation_deg=2),
        look=None,
        command_count=3,
        reason=None,
        pass_id=7,
    )
    dumped = status.model_dump(mode="json")
    assert dumped["state"] == "tracking"
    assert dumped["path_mode"] == "flip"
    assert dumped["aos"] == "2026-12-01T20:00:00Z"
    assert rig.tracker.status.model_dump(mode="json")["state"] == "idle"


async def test_restart_waits_for_the_previous_run_to_end(rig, satellite, p, passes):
    finishing, release = asyncio.Event(), asyncio.Event()
    record_finish = rig.history.finish

    async def slow_finish(*args: Any) -> None:
        finishing.set()
        await release.wait()
        await record_finish(*args)

    rig.history.finish = slow_finish
    sleepers: list[asyncio.Task[Any] | None] = []

    async def fake_sleep(_: float) -> None:
        sleepers.append(asyncio.current_task())
        if len(sleepers) > 1:
            await asyncio.Event().wait()
        rig.clock.set(p.los)

    tracker = rig.make(sleep=fake_sleep)
    await tracker.start(satellite, p)
    await finishing.wait()
    restart = asyncio.create_task(tracker.start(satellite, passes[1]))
    for _ in range(5):
        await asyncio.sleep(0)
    release.set()
    status = await restart
    for _ in range(5):
        await asyncio.sleep(0)

    assert status.aos == passes[1].aos
    assert (await rig.history.recent())[1].outcome_reason == "pass over"
    first_run = sleepers[0]
    assert first_run is not None and first_run.done()
    assert [task is first_run for task in sleepers] == [True, False]


def tick_then_hang(rig: Rig, at: datetime, ticks: int) -> Callable[[float], Awaitable[None]]:
    """A sleep that sets the clock to ``at`` and lets ``ticks`` ticks run, then blocks."""
    calls: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        calls.append(seconds)
        if len(calls) > ticks:
            await asyncio.Event().wait()
        rig.clock.set(max(rig.clock.now(), at))
        await asyncio.sleep(0)

    return fake_sleep


@pytest.mark.parametrize("driver_cls", [Gated])
async def test_stop_during_a_device_call_waits_for_the_tick(rig, satellite, p):
    sim = rig.sim
    assert isinstance(sim, Gated)
    tracker = rig.make(sleep=tick_then_hang(rig, p.aos - LEAD, ticks=2))
    sim.gate, sim.entered = asyncio.Event(), asyncio.Event()
    await tracker.start(satellite, p)
    await sim.entered.wait()
    stopping = asyncio.create_task(tracker.stop())
    for _ in range(5):
        await asyncio.sleep(0)
    assert not stopping.done()
    sim.gate.set()
    await stopping

    assert rig.station.supervisor(ROTOR).health.state is DeviceState.CONNECTED
    assert tracker.status.state is TrackState.ABORTED
    assert tracker.status.reason == "stopped by operator"
    assert tracker.status.readback is not None
    assert (await rig.history.recent())[0].outcome_reason == "stopped by operator"


async def test_start_after_aos_tracks_without_prepositioning(rig, satellite, p):
    tracker = rig.tracker
    rig.clock.set(p.aos + timedelta(minutes=3))
    await tracker.start(satellite, p)
    await rig.tick()
    assert tracker.status.state is TrackState.TRACKING
    assert tracker.status.look is not None
    assert tracker.status.commanded is not None
    assert tracker.status.commanded.azimuth_deg == pytest.approx(tracker.status.look.azimuth_deg)
    assert tracker.status.command_count == 1
    states = [e["data"]["state"] for e in rig.events.of("track.state")]
    assert states == ["armed", "tracking"]


@pytest.mark.parametrize("driver_cls", [Garbled])
async def test_unexpected_error_halts_the_rotator(rig, satellite, p):
    tracker = rig.make(sleep=tick_then_hang(rig, p.aos - LEAD, ticks=2))
    await tracker.start(satellite, p)
    await rig.events.until(TrackState.ABORTED)
    await tracker.stop()

    assert tracker.status.reason is not None
    assert "azimuth_deg" in tracker.status.reason
    assert rig.station.supervisor(ROTOR).health.state is DeviceState.CONNECTED
    assert rig.sim.target == AzEl(azimuth_deg=0, elevation_deg=0)


async def test_preposition_waits_for_a_start_in_progress(rig, satellite, p, passes):
    release = asyncio.Event()
    record_start = rig.history.start

    async def slow_start(*args: Any) -> int:
        await release.wait()
        return await record_start(*args)

    rig.history.start = slow_start
    starting = asyncio.create_task(rig.tracker.start(satellite, p))
    for _ in range(5):
        await asyncio.sleep(0)
    prepositioning = asyncio.create_task(rig.tracker.preposition(satellite, passes[1]))
    for _ in range(5):
        await asyncio.sleep(0)
    assert not prepositioning.done()
    release.set()
    await starting
    with pytest.raises(TrackBusy):
        await prepositioning
    assert rig.sim.target == AzEl(azimuth_deg=0, elevation_deg=0)


async def test_satellite_without_elements_is_a_key_error(rig, p):
    bare = Satellite(
        norad_id=25544,
        name="ISS (ZARYA)",
        elements=None,
        transponders=[],
        config=SatelliteConfig(norad_id=25544),
    )
    with pytest.raises(KeyError, match="no elements for satellite 25544"):
        await rig.tracker.start(bare, p)
    with pytest.raises(KeyError, match="no elements for satellite 25544"):
        await rig.tracker.preposition(bare, p)
    assert rig.tracker.status.state is TrackState.IDLE


@pytest.mark.parametrize("driver_cls", [Flaky])
async def test_failing_park_aborts_once_the_watchdog_trips(rig, satellite, p):
    tracker, sim = rig.tracker, rig.sim
    assert isinstance(sim, Flaky)
    await tracker.start(satellite, p)
    rig.clock.set(p.los - SECOND)
    await rig.tick()
    await rig.tick()
    rig.clock.set(p.los)
    await rig.tick()
    assert tracker.status.state is TrackState.PARKING
    sim.fail_set = OSError("serial line dropped")
    await rig.tick_every_second(15)
    assert tracker.status.state is TrackState.PARKING
    await rig.tick_every_second(1)

    assert tracker.status.state is TrackState.ABORTED
    assert tracker.status.reason == "readback failed for 15 s"
    assert rig.station.supervisor(ROTOR).health.state is DeviceState.FAULTED
    assert (await rig.history.recent())[0].outcome == "aborted"


@pytest.mark.parametrize("driver_cls", [Flaky])
async def test_rejected_command_while_tracking_aborts(rig, satellite, p):
    tracker, sim = rig.tracker, rig.sim
    assert isinstance(sim, Flaky)
    await tracker.start(satellite, p)
    rig.clock.set(p.aos)
    await rig.tick()
    await rig.tick()
    assert tracker.status.state is TrackState.TRACKING
    sim.fail_set = CommandRejected("elevation out of range")
    rig.clock.set(p.aos + timedelta(minutes=2))
    await rig.tick()

    assert tracker.status.state is TrackState.ABORTED
    assert tracker.status.reason == "elevation out of range"
    assert (await rig.history.recent())[0].outcome_reason == "elevation out of range"


@pytest.mark.parametrize("driver_cls", [Flaky])
async def test_refused_park_completes_the_pass(rig, satellite, p):
    tracker, sim = rig.tracker, rig.sim
    assert isinstance(sim, Flaky)
    await tracker.start(satellite, p)
    rig.clock.set(p.los - SECOND)
    await rig.tick()
    await rig.tick()
    rig.clock.set(p.los)
    await rig.tick()
    assert tracker.status.state is TrackState.PARKING
    sim.fail_set = CommandRejected("home outside limits")
    await rig.tick()

    assert tracker.status.state is TrackState.DONE
    assert tracker.status.reason == "park refused: home outside limits"
    record = (await rig.history.recent())[0]
    assert record.outcome == "completed"
    assert record.outcome_reason == "park refused: home outside limits"


async def test_pass_sampling_runs_off_the_event_loop(rig, satellite, p, monkeypatch):
    threads: list[threading.Thread] = []
    sample = track_module.pass_points

    def recording(*args: Any, **kwargs: Any) -> Any:
        threads.append(threading.current_thread())
        return sample(*args, **kwargs)

    monkeypatch.setattr(track_module, "pass_points", recording)
    await rig.tracker.preposition(satellite, p)
    await rig.tracker.start(satellite, p)
    assert len(threads) == 2
    assert threading.main_thread() not in threads


async def fail_history_write(*_: Any) -> None:
    raise sqlite3.OperationalError("disk I/O error")


async def test_stop_halts_the_rotator_when_the_history_write_fails(rig, satellite, p):
    await rig.to_prepositioning(satellite, p)
    rig.clock.advance(5)
    rig.history.finish = fail_history_write
    with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
        await rig.tracker.stop()
    position = await rig.sim.get_position()
    assert position.azimuth_deg == pytest.approx(30)
    assert rig.sim.target == position
    assert rig.tracker.status.state is TrackState.ABORTED


@pytest.mark.parametrize("driver_cls", [Garbled])
async def test_failed_run_halts_the_rotator_when_the_history_write_fails(rig, satellite, p):
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 1:
            rig.clock.set(p.aos - LEAD)
        elif len(sleeps) == 2:
            rig.clock.advance(5)
        else:
            await asyncio.Event().wait()
        await asyncio.sleep(0)

    rig.history.finish = fail_history_write
    tracker = rig.make(sleep=fake_sleep)
    await tracker.start(satellite, p)
    await rig.events.until(TrackState.ABORTED)
    position = await SimRotator.get_position(rig.sim)
    assert position.azimuth_deg == pytest.approx(30)
    assert rig.sim.target == position


EL_OFFSET = 3.0


def offset_settings() -> Settings:
    settings = make_settings()
    rotator = settings.devices[0].model_copy(update={"el_offset_deg": EL_OFFSET})
    return settings.model_copy(update={"devices": [rotator]})


@pytest.mark.parametrize("settings", [offset_settings()])
async def test_flip_pass_with_an_elevation_offset_runs_to_done(rig, satellite, passes):
    tracker, sim = rig.tracker, rig.sim
    flip = passes[1]
    assert sim.capabilities.el_max_deg == 180
    await tracker.start(satellite, flip)
    assert tracker.status.path_mode is PathMode.FLIP

    rig.clock.set(flip.aos - LEAD)
    await rig.tick()
    checked = 0
    while rig.clock.now() < flip.los:
        count = tracker.status.command_count
        await rig.tick_every_second(1)
        status, sent = tracker.status, sim.target.elevation_deg
        moved = status.command_count > count
        if status.state is not TrackState.TRACKING or not moved or sent >= 180:
            continue
        assert status.look is not None
        assert sent > 90 + EL_OFFSET
        assert sent == pytest.approx(180 - status.look.elevation_deg + EL_OFFSET)
        checked += 1
    assert checked > 10
    while tracker.status.state is TrackState.PARKING:
        await rig.tick_every_second(1)

    assert tracker.status.state is TrackState.DONE
    assert tracker.status.reason == "parked"
    record = (await rig.history.recent())[0]
    assert record.outcome == "completed"
