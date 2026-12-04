"""Tests for the pass tracker state machine."""

import asyncio
import contextlib
import itertools
import sqlite3
import threading
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from stams.api.events import EventHub
from stams.catalog.models import ElementSet, Satellite, Transponder
from stams.catalog.omm import parse_omm_csv
from stams.config import (
    DeviceConfig,
    DopplerConfig,
    Location,
    RetuneThresholds,
    SatelliteConfig,
    SchedulerConfig,
    Settings,
    TransponderOverride,
    TuningMode,
)
from stams.db import open_db
from stams.doppler.engine import Calibration
from stams.doppler.frames import from_radio_downlink, to_radio_downlink, to_radio_uplink
from stams.drivers.civ import decode_frequency, encode_frequency
from stams.drivers.errors import CommandRejected
from stams.drivers.hamlib_net import HamlibNetRadio
from stams.drivers.health import DeviceState
from stams.drivers.icom_civ import IcomCivRadio
from stams.drivers.radio import Role, Vfo
from stams.drivers.rotator import AzEl
from stams.drivers.sim_radio import SimRadio
from stams.drivers.sim_rotator import SimRotator
from stams.errors import ConfigError
from stams.predict.observer import LocationUnset, Observer
from stams.predict.passes import Pass, find_passes
from stams.predict.propagate import look_at, satellite_from_elements
from stams.station.station import Station
from stams.tracker import track as track_module
from stams.tracker.history import PassHistory
from stams.tracker.path import PathMode
from stams.tracker.status import TrackIdle, TrackOrigin
from stams.tracker.tracker import TrackBusy, Tracker, TrackState, TrackStatus
from tests.drivers.fakes import FakeCivRig, FakeHamlibDaemon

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


UP_HZ = 145_850_000
DOWN_HZ = 436_795_000
FM_RETUNE_HZ = RetuneThresholds().fm_hz
RADIO_RETRY_S = DopplerConfig().radio_retry_seconds


def fm_transponder(uuid: str = "fm-1", down_hz: int = DOWN_HZ) -> Transponder:
    return Transponder(
        uuid=uuid,
        norad_id=25544,
        description="FM voice",
        kind="transceiver",
        uplink_low_hz=UP_HZ,
        uplink_high_hz=UP_HZ,
        downlink_low_hz=down_hz,
        downlink_high_hz=down_hz,
        uplink_mode="FM",
        downlink_mode="FM",
        inverting=False,
        baud=None,
        subtone_hz=67.0,
        callsign=None,
        status="active",
        source="test",
    )


def make_satellite(
    elements: ElementSet,
    overrides: dict[Role, str] | None = None,
    transponders: list[Transponder] | None = None,
    config: SatelliteConfig | None = None,
) -> Satellite:
    return Satellite(
        norad_id=25544,
        name="ISS (ZARYA)",
        elements=elements,
        transponders=transponders or [],
        config=config or SatelliteConfig(norad_id=25544, device_overrides=overrides or {}),
    )


@pytest.fixture
def satellite(elements) -> Satellite:
    return make_satellite(elements)


@pytest.fixture
def fm_satellite(elements) -> Satellite:
    return make_satellite(elements, transponders=[fm_transponder()])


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


class UnknownHome(SimRotator):
    """A sim rotator with a native park that does not say where home is."""

    async def park(self) -> None:
        await self.set_position(AzEl(azimuth_deg=0, elevation_deg=0))


class LateStart(SimRotator):
    """A native park with an unreported home that holds still until ``begin`` is called."""

    async def park(self) -> None:
        await self.stop()

    async def begin(self) -> None:
        await self.set_position(AzEl(azimuth_deg=0, elevation_deg=0))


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


RADIOS = [
    DeviceConfig(
        name="rig",
        driver="sim_radio",
        roles=[Role.UPLINK, Role.DOWNLINK],
        settings={"full_duplex": True, "coverage_mhz": [(144, 148), (430, 450)]},
    ),
    DeviceConfig(
        name="sdr",
        driver="sim_radio",
        roles=[Role.DOWNLINK],
        settings={"full_duplex": False, "coverage_mhz": [(430, 440)]},
    ),
    DeviceConfig(
        name="hf",
        driver="sim_radio",
        roles=[Role.UPLINK],
        settings={"full_duplex": False, "coverage_mhz": [(1.8, 30)]},
    ),
]


def make_settings(
    *,
    rotator: bool = True,
    park_at_los: bool = True,
    tick_hz: float = 1.0,
    radios: bool = False,
    doppler: DopplerConfig | None = None,
):
    devices = [DeviceConfig(name=ROTOR, driver="sim", roles=[Role.ROTATOR])] if rotator else []
    return Settings(
        devices=devices + (RADIOS if radios else []),
        scheduler=SchedulerConfig(park_at_los=park_at_los),
        doppler=doppler or DopplerConfig(),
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

    def radio(self, name: str) -> SimRadio:
        device = self.station.supervisor(name).device
        assert isinstance(device, SimRadio)
        return device

    def range_rate(self, satellite: Satellite) -> float:
        assert satellite.elements is not None
        sat = satellite_from_elements(satellite.elements)
        return look_at(self.observer, sat, self.clock.now()).range_rate_m_s

    async def to_prepositioning(self, satellite: Satellite, p: Pass) -> None:
        await self.tracker.start(satellite, p)
        self.clock.set(p.aos - LEAD)
        await self.tracker.tick()
        assert self.tracker.status.state is TrackState.PREPOSITIONING

    async def to_parking(self, satellite: Satellite, p: Pass) -> None:
        """Track the last minute of a pass and reach LOS, where the tracker starts parking."""
        await self.tracker.start(satellite, p)
        self.clock.set(p.los - timedelta(minutes=1))
        await self.tick()
        while self.clock.now() < p.los:
            await self.tick_every_second(1)
        assert self.tracker.status.state is TrackState.PARKING
        readback = self.tracker.status.readback
        assert readback is not None and readback.azimuth_deg > 30

    async def tick(self) -> None:
        """Tick once, collecting events so a long pass cannot fill the subscriber queue."""
        await self.tracker.tick()
        self.events.drain()

    async def tick_every_second(self, seconds: int) -> None:
        for _ in range(seconds):
            self.clock.advance(1)
            await self.tick()


@contextlib.asynccontextmanager
async def started_rig(  # noqa: PLR0913 - keyword-only driver registries
    settings: Settings,
    clock: FakeClock,
    observer: Observer,
    tmp_path: Path,
    *,
    radios: dict[str, type] | None = None,
    driver_cls: type[SimRotator] = SimRotator,
) -> AsyncGenerator[Rig]:
    """Start a station with the sim radio plus ``radios``, and wire a tracker rig to it."""
    registry = {"sim_radio": SimRadio, **(radios or {})}
    station = Station(lambda: settings, registry, {"sim": clocked(clock, driver_cls)})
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


@pytest.fixture
async def rig(settings, driver_cls, clock, observer, tmp_path: Path) -> AsyncIterator[Rig]:
    async with started_rig(settings, clock, observer, tmp_path, driver_cls=driver_cls) as built:
        yield built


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
    assert tracker.status.state is TrackState.PARKING
    assert sim.target == AzEl(azimuth_deg=0, elevation_deg=0)
    while tracker.status.state is TrackState.PARKING:
        await rig.tick_every_second(1)
    assert tracker.status.state is TrackState.DONE and tracker.status.reason == "parked"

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


async def test_start_records_its_origin(rig, satellite, p):
    tracker = rig.tracker
    status = await tracker.start(satellite, p, origin=TrackOrigin.SCHEDULER)
    assert status.origin is TrackOrigin.SCHEDULER
    await tracker.tick()
    assert tracker.status.origin is TrackOrigin.SCHEDULER


async def test_default_origin_is_manual(rig, satellite, p):
    status = await rig.tracker.start(satellite, p)
    assert status.origin is TrackOrigin.MANUAL
    assert status.model_dump()["origin"] == "manual"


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


async def test_stop_while_tracking_aborts(rig, satellite, p):
    tracker = rig.tracker
    await tracker.start(satellite, p)
    rig.clock.set(p.aos + timedelta(seconds=30))
    await rig.tick()
    assert tracker.status.state is TrackState.TRACKING
    await tracker.stop("preempted by operator")

    assert tracker.status.state is TrackState.ABORTED
    record = (await rig.history.recent())[0]
    assert (record.outcome, record.outcome_reason) == ("aborted", "preempted by operator")


async def test_stop_while_parking_completes_the_pass(rig, satellite, p):
    tracker, sim = rig.tracker, rig.sim
    await rig.to_parking(satellite, p)
    await rig.tick()
    assert tracker.status.state is TrackState.PARKING
    rig.clock.advance(1)
    await tracker.stop("preempted by operator")

    assert tracker.status.state is TrackState.DONE
    assert tracker.status.reason == "park cut short: preempted by operator"
    assert sim.target == await sim.get_position()
    assert separation(sim.target, HOME) > rig.settings.tracker.stall_deg
    record = (await rig.history.recent())[0]
    assert (record.outcome, record.outcome_reason) == (
        "completed",
        "park cut short: preempted by operator",
    )
    assert rig.events.of("track.state")[-1]["data"]["state"] == "done"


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
        transponder_uuid="fm-1",
        uplink="rig",
        downlink="rig",
        followers=["sdr"],
        f_down_sat=DOWN_HZ,
        f_up_sat=UP_HZ,
        f_down_radio=DOWN_HZ + 9000,
        f_up_radio=UP_HZ - 3000,
        retune_count=4,
        tuning=TuningMode.UPLINK_ONLY,
        cal_down_hz=150,
        cal_up_hz=-40,
    )
    dumped = status.model_dump(mode="json")
    assert dumped["state"] == "tracking"
    assert dumped["path_mode"] == "flip"
    assert dumped["aos"] == "2026-12-01T20:00:00Z"
    assert dumped["tuning"] == "uplink_only"
    assert dumped["followers"] == ["sdr"]
    assert rig.tracker.status.model_dump(mode="json")["state"] == "idle"


async def test_restart_waits_for_the_previous_run_to_end(rig, satellite, p, passes):
    finishing, release = asyncio.Event(), asyncio.Event()
    record_finish = rig.history.finish

    async def slow_finish(*args: Any, **kwargs: Any) -> None:
        finishing.set()
        await release.wait()
        await record_finish(*args, **kwargs)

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

    async def slow_start(*args: Any, **kwargs: Any) -> int:
        await release.wait()
        return await record_start(*args, **kwargs)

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


HOME = AzEl(azimuth_deg=0, elevation_deg=0)


def separation(a: AzEl, b: AzEl) -> float:
    return max(abs(a.azimuth_deg - b.azimuth_deg), abs(a.elevation_deg - b.elevation_deg))


async def test_park_ends_parked_only_once_the_readback_reaches_home(rig, satellite, p):
    tracker = rig.tracker
    await rig.to_parking(satellite, p)
    await rig.tick()
    assert tracker.status.state is TrackState.PARKING
    assert tracker.status.commanded == HOME
    readbacks: list[AzEl] = []
    while tracker.status.state is TrackState.PARKING:
        await rig.tick_every_second(1)
        assert tracker.status.readback is not None
        readbacks.append(tracker.status.readback)

    assert tracker.status.state is TrackState.DONE
    assert tracker.status.reason == "parked"
    stall_deg = rig.settings.tracker.stall_deg
    assert len(readbacks) > 2
    assert all(separation(r, HOME) > stall_deg for r in readbacks[:-1])
    assert separation(readbacks[-1], HOME) <= stall_deg
    record = (await rig.history.recent())[0]
    assert (record.outcome, record.outcome_reason) == ("completed", "parked")


async def test_jam_during_park_aborts_with_the_watchdog_reason(rig, satellite, p):
    tracker = rig.tracker
    await rig.to_parking(satellite, p)
    await rig.tick()
    assert tracker.status.readback is not None
    assert separation(tracker.status.readback, HOME) > rig.settings.tracker.stall_deg
    rig.sim.jam()
    await rig.tick_every_second(15)
    assert tracker.status.state is TrackState.PARKING
    await rig.tick_every_second(1)

    reason = "no progress toward az 0.0 el 0.0 for 15 s"
    assert tracker.status.state is TrackState.ABORTED
    assert tracker.status.reason == reason
    assert rig.station.supervisor(ROTOR).health.state is DeviceState.FAULTED
    alerts = [e["data"] for e in rig.events.of("track.alert")]
    assert alerts == [{"reason": reason, "rotator": ROTOR, "norad_id": 25544}]
    record = (await rig.history.recent())[0]
    assert (record.outcome, record.outcome_reason) == ("aborted", reason)


AZ_OFFSET = 10.0


def az_offset_settings() -> Settings:
    settings = make_settings()
    rotator = settings.devices[0].model_copy(update={"az_offset_deg": AZ_OFFSET})
    return settings.model_copy(update={"devices": [rotator]})


@pytest.mark.parametrize("settings", [az_offset_settings()])
async def test_park_with_an_azimuth_offset_ends_at_home_in_the_antenna_frame(rig, satellite, p):
    tracker = rig.tracker
    assert rig.settings.tracker.stall_deg < AZ_OFFSET
    await rig.to_parking(satellite, p)
    await rig.tick()
    home = AzEl(azimuth_deg=-AZ_OFFSET, elevation_deg=0)
    assert tracker.status.commanded == home
    while tracker.status.state is TrackState.PARKING:
        await rig.tick_every_second(1)

    assert tracker.status.state is TrackState.DONE
    assert tracker.status.reason == "parked"
    assert tracker.status.readback is not None
    assert separation(tracker.status.readback, home) <= rig.settings.tracker.stall_deg
    assert rig.sim.target == HOME


async def park_readbacks(rig: Rig, step_seconds: float) -> list[tuple[float, AzEl]]:
    """Tick every ``step_seconds`` while parking; return each readback with its time."""
    readbacks: list[tuple[float, AzEl]] = []
    while rig.tracker.status.state is TrackState.PARKING:
        rig.clock.advance(step_seconds)
        await rig.tick()
        assert rig.tracker.status.readback is not None
        readbacks.append((rig.clock.monotonic(), rig.tracker.status.readback))
    return readbacks


def assert_settled_after_motion(readbacks: list[tuple[float, AzEl]], min_motion: float) -> None:
    """The last 2 s of readbacks are home and still; earlier ones were moving toward it."""
    end = readbacks[-1][0]
    dwell = [r for t, r in readbacks if t >= end - 2]
    assert readbacks[-1][1] == HOME
    assert all(separation(r, HOME) < min_motion for r in dwell)
    assert any(separation(r, HOME) > min_motion for _, r in readbacks[: -len(dwell)])


@pytest.mark.parametrize("driver_cls", [UnknownHome])
async def test_park_with_unknown_home_ends_once_the_readback_settles(rig, satellite, p):
    tracker = rig.tracker
    await rig.to_parking(satellite, p)
    await rig.tick()
    assert tracker.status.state is TrackState.PARKING
    assert tracker.status.commanded is None
    readbacks = await park_readbacks(rig, 1)

    assert tracker.status.state is TrackState.DONE
    assert tracker.status.reason == "parked"
    assert_settled_after_motion(readbacks, rig.settings.tracker.stall_min_motion_deg)


@pytest.mark.parametrize("driver_cls", [UnknownHome])
async def test_park_with_unknown_home_at_a_fast_tick_waits_for_the_dwell(rig, satellite, p):
    tracker = rig.tracker
    await rig.to_parking(satellite, p)
    await rig.tick()
    readbacks = await park_readbacks(rig, 0.2)

    assert tracker.status.state is TrackState.DONE
    assert tracker.status.reason == "parked"
    assert_settled_after_motion(readbacks, rig.settings.tracker.stall_min_motion_deg)


@pytest.mark.parametrize("driver_cls", [LateStart])
async def test_park_with_unknown_home_waits_for_a_late_start(rig, satellite, p):
    tracker, sim = rig.tracker, rig.sim
    assert isinstance(sim, LateStart)
    await rig.to_parking(satellite, p)
    await rig.tick()
    await rig.tick_every_second(10)
    assert tracker.status.state is TrackState.PARKING
    await sim.begin()
    readbacks = await park_readbacks(rig, 1)

    assert tracker.status.state is TrackState.DONE
    assert tracker.status.reason == "parked"
    assert_settled_after_motion(readbacks, rig.settings.tracker.stall_min_motion_deg)


@pytest.mark.parametrize("driver_cls", [UnknownHome])
async def test_jammed_park_with_unknown_home_ends_unverified(rig, satellite, p, caplog):
    tracker = rig.tracker
    await rig.to_parking(satellite, p)
    await rig.tick()
    rig.sim.jam()
    await rig.tick_every_second(14)
    assert tracker.status.state is TrackState.PARKING
    await rig.tick_every_second(1)

    reason = "park unverified: no motion in 15 s"
    assert tracker.status.state is TrackState.DONE
    assert tracker.status.reason == reason
    assert rig.station.supervisor(ROTOR).health.state is DeviceState.CONNECTED
    assert rig.events.of("track.alert") == []
    assert reason in caplog.text
    record = (await rig.history.recent())[0]
    assert (record.outcome, record.outcome_reason) == ("completed", reason)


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


async def fail_history_write(*_: Any, **__: Any) -> None:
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


RADIO_SETTINGS = make_settings(radios=True)


def set_frequencies(radio: SimRadio) -> list[str]:
    return [c for c in radio.commands if c.startswith("set_frequency")]


def main_frequencies(radio: SimRadio) -> list[int]:
    prefix = "set_frequency MAIN "
    return [int(c.removeprefix(prefix)) for c in radio.commands if c.startswith(prefix)]


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_pass_configures_radios_before_prepositioning_and_tunes_each_tick(
    rig, fm_satellite, p
):
    tracker, rig_radio, sdr = rig.tracker, rig.radio("rig"), rig.radio("sdr")
    status = await tracker.start(fm_satellite, p)
    assert (status.transponder_uuid, status.uplink, status.downlink) == ("fm-1", "rig", "rig")
    assert status.followers == ["sdr"]
    assert status.tuning is TuningMode.FULL
    assert (status.f_down_sat, status.f_down_radio, status.retune_count) == (None, None, 0)
    assert rig_radio.commands == []

    rig.clock.set(p.aos - LEAD)
    await rig.tick()
    rr = rig.range_rate(fm_satellite)
    down, up = to_radio_downlink(DOWN_HZ, rr), to_radio_uplink(UP_HZ, rr)
    assert rig_radio.commands == [
        "configure downlink=MAIN uplink=SUB",
        "set_mode MAIN FM",
        "set_mode SUB FM",
        "set_subtone 67.0",
        f"set_frequency MAIN {down}",
        f"set_frequency SUB {up}",
    ]
    assert sdr.commands == [
        "configure downlink=CURRENT",
        "set_mode CURRENT FM",
        f"set_frequency CURRENT {down}",
    ]
    assert rig.radio("hf").commands == []
    status = tracker.status
    assert (status.f_down_sat, status.f_up_sat) == (DOWN_HZ, UP_HZ)
    assert (status.f_down_radio, status.f_up_radio, status.retune_count) == (down, up, 3)

    rig.clock.set(p.aos)
    await rig.tick()
    tracked = 0
    while rig.clock.now() + SECOND < p.los:
        await rig.tick_every_second(1)
        status = tracker.status
        assert status.state is TrackState.TRACKING and status.look is not None
        expected = to_radio_downlink(DOWN_HZ, status.look.range_rate_m_s)
        assert status.f_down_radio == expected
        main = await rig_radio.get_frequency(Vfo.MAIN)
        assert abs(main - expected) <= FM_RETUNE_HZ
        assert await sdr.get_frequency(Vfo.CURRENT) == main
        tracked += 1
    assert tracked > 100
    while tracker.status.state in {TrackState.TRACKING, TrackState.PARKING}:
        await rig.tick_every_second(1)

    status = tracker.status
    assert status.state is TrackState.DONE
    assert [c for c in rig_radio.commands if c.startswith("configure")] == [
        "configure downlink=MAIN uplink=SUB"
    ]
    sent = len(set_frequencies(rig_radio)) + len(set_frequencies(sdr))
    assert status.retune_count == sent > 10
    record = (await rig.history.recent())[0]
    assert (record.outcome, record.retune_count) == ("completed", status.retune_count)


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_dial_turn_on_primary_moves_uplink(rig, fm_satellite, p):
    tracker, rig_radio = rig.tracker, rig.radio("rig")
    await tracker.start(fm_satellite, p)
    rig.clock.set(p.aos + timedelta(minutes=2))
    await rig.tick()
    main = await rig_radio.get_frequency(Vfo.MAIN)
    mains_sent = [c for c in rig_radio.commands if c.startswith("set_frequency MAIN")]

    rig_radio.turn_dial(Vfo.MAIN, 2000)
    await rig.tick()

    status = tracker.status
    assert status.look is not None
    rr = status.look.range_rate_m_s
    assert status.f_down_sat == from_radio_downlink(main + 2000, rr)
    assert status.f_down_sat == pytest.approx(DOWN_HZ + 2000, abs=1)
    assert status.f_up_sat == UP_HZ + (status.f_down_sat - DOWN_HZ)
    assert rig_radio.commands[-1] == f"set_frequency SUB {to_radio_uplink(status.f_up_sat, rr)}"
    assert [c for c in rig_radio.commands if c.startswith("set_frequency MAIN")] == mains_sent
    assert status.f_down_radio is not None
    assert abs(status.f_down_radio - (main + 2000)) <= 1
    assert await rig.radio("sdr").get_frequency(Vfo.CURRENT) == status.f_down_radio


@pytest.mark.parametrize(
    "settings",
    [make_settings(radios=True, doppler=DopplerConfig(tuning=TuningMode.UPLINK_ONLY))],
)
async def test_dial_turn_leaves_followers_alone_when_the_downlink_is_not_tuned(
    rig, fm_satellite, p
):
    tracker, rig_radio = rig.tracker, rig.radio("rig")
    await rig_radio.set_frequency(Vfo.MAIN, DOWN_HZ)
    rig_radio.commands.clear()
    await tracker.start(fm_satellite, p)
    rig.clock.set(p.aos + timedelta(minutes=2))
    await rig.tick()
    await rig.tick()
    rig_radio.turn_dial(Vfo.MAIN, 2000)
    await rig.tick()

    assert tracker.status.look is not None
    rr = tracker.status.look.range_rate_m_s
    assert tracker.status.f_down_sat == from_radio_downlink(DOWN_HZ + 2000, rr)
    assert set_frequencies(rig.radio("sdr")) == []
    assert all(c.startswith("set_frequency SUB") for c in set_frequencies(rig_radio))


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_radio_refusal_alerts_once_and_keeps_tracking(rig, fm_satellite, p, caplog):
    tracker, sdr = rig.tracker, rig.radio("sdr")
    attempts: list[datetime] = []

    async def refuse(vfo: Vfo, hz: int) -> None:
        attempts.append(rig.clock.now())
        raise CommandRejected(f"{vfo.name} frequency {hz} Hz is outside coverage")

    sdr.set_frequency = refuse
    await tracker.start(fm_satellite, p)
    rig.clock.set(p.aos - timedelta(seconds=15))
    await rig.tick()

    assert len(attempts) == 1
    alerts = [e["data"] for e in rig.events.of("track.alert")]
    assert len(alerts) == 1
    assert alerts[0]["device"] == "sdr" and alerts[0]["norad_id"] == 25544
    assert alerts[0]["reason"].startswith("sdr: CURRENT frequency ")
    assert "sdr" in caplog.text and "outside coverage" in caplog.text
    assert len(set_frequencies(rig.radio("rig"))) == 2

    await rig.tick_every_second(int(RADIO_RETRY_S) - 1)
    assert len(attempts) == 1
    await rig.tick_every_second(1)
    assert len(attempts) == 2
    await rig.tick_every_second(30)

    assert tracker.status.state is TrackState.TRACKING
    assert len(rig.events.of("track.alert")) == 1
    gaps = [later - earlier for earlier, later in itertools.pairwise(attempts)]
    assert len(attempts) == 5
    assert all(gap == timedelta(seconds=RADIO_RETRY_S) for gap in gaps)
    assert tracker.status.look is not None
    expected = to_radio_downlink(DOWN_HZ, tracker.status.look.range_rate_m_s)
    assert abs(await rig.radio("rig").get_frequency(Vfo.MAIN) - expected) <= FM_RETUNE_HZ


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_failed_primary_is_retuned_after_the_retry_interval(rig, fm_satellite, p):
    tracker, rig_radio, sdr = rig.tracker, rig.radio("rig"), rig.radio("sdr")
    await tracker.start(fm_satellite, p)
    rig.clock.set(p.max_time)
    await rig.tick()
    mains = len(main_frequencies(rig_radio))
    sdr_sends = len(set_frequencies(sdr))
    await rig.station.supervisor("rig").stop()

    await rig.tick_every_second(4 * int(RADIO_RETRY_S))
    alerts = [e["data"] for e in rig.events.of("track.alert")]
    assert [a["device"] for a in alerts] == ["rig"]
    assert "device is disconnected" in alerts[0]["reason"]
    assert tracker.status.state is TrackState.TRACKING
    assert len(set_frequencies(sdr)) > sdr_sends
    assert len(main_frequencies(rig_radio)) == mains

    await rig.station.supervisor("rig").start()
    await rig.tick_every_second(1)
    assert tracker.status.look is not None
    expected = to_radio_downlink(DOWN_HZ, tracker.status.look.range_rate_m_s)
    assert main_frequencies(rig_radio)[mains:] == [expected]
    assert await sdr.get_frequency(Vfo.CURRENT) == expected
    assert len(rig.events.of("track.alert")) == 1


def configures(radio: SimRadio) -> list[str]:
    return [c for c in radio.commands if c.startswith("configure")]


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
@pytest.mark.parametrize(("refused", "other"), [("rig", "sdr"), ("sdr", "rig")])
async def test_failed_configure_is_retried_after_the_retry_interval(
    rig, fm_satellite, p, refused, other
):
    tracker, failing, working = rig.tracker, rig.radio(refused), rig.radio(other)
    configured = failing.configure
    refusals = [CommandRejected(f"{refused}: sat mode refused")]

    async def configure_once_refused(assignment: Any) -> None:
        if refusals:
            raise refusals.pop()
        await configured(assignment)

    failing.configure = configure_once_refused
    await tracker.start(fm_satellite, p)
    rig.clock.set(p.aos - LEAD)
    await rig.tick()
    alerts = [e["data"] for e in rig.events.of("track.alert")]
    reason = f"{refused}: sat mode refused"
    assert alerts == [{"reason": reason, "device": refused, "norad_id": 25544}]
    assert failing.commands == []
    assert len(configures(working)) == 1
    assert working.commands[0].startswith("configure")
    assert set_frequencies(working) != []

    await rig.tick_every_second(int(RADIO_RETRY_S) - 1)
    assert failing.commands == []
    await rig.tick_every_second(1)
    assert len(configures(failing)) == 1
    assert failing.commands[0].startswith("configure")
    assert set_frequencies(failing) != []
    assert len(configures(working)) == 1
    assert len(rig.events.of("track.alert")) == 1
    assert tracker.status.state is TrackState.PREPOSITIONING


async def power_cycle(rig: Rig, name: str) -> None:
    """Fault a radio's supervisor and wait for it to reconnect."""
    supervisor = rig.station.supervisor(name)
    reconnected = asyncio.Event()

    async def instant(_delay: float) -> None:
        return None

    # The station builds its supervisors with the default backoff sleep and has no way to
    # pass another, so the reconnect delay is replaced here to keep the test instant.
    supervisor._sleep = instant
    supervisor.on_health(
        lambda _n, h: reconnected.set() if h.state is DeviceState.CONNECTED else None
    )
    await supervisor.fault("power cycled")
    await asyncio.wait_for(reconnected.wait(), timeout=1)


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_reconnected_radio_is_configured_again_before_it_is_tuned(rig, fm_satellite, p):
    tracker, rig_radio, sdr = rig.tracker, rig.radio("rig"), rig.radio("sdr")
    await tracker.start(fm_satellite, p)
    rig.clock.set(p.aos)
    await rig.tick_every_second(5)
    assert configures(rig_radio) == ["configure downlink=MAIN uplink=SUB"]
    before = len(rig_radio.commands)

    await power_cycle(rig, "rig")
    await rig.tick_every_second(1)

    assert rig_radio.commands[before : before + 4] == [
        "configure downlink=MAIN uplink=SUB",
        "set_mode MAIN FM",
        "set_mode SUB FM",
        "set_subtone 67.0",
    ]
    while tracker.status.state in {TrackState.TRACKING, TrackState.PARKING}:
        await rig.tick_every_second(1)
    assert any(c.startswith("set_frequency") for c in rig_radio.commands[before + 4 :])
    assert configures(rig_radio) == ["configure downlink=MAIN uplink=SUB"] * 2
    assert configures(sdr) == ["configure downlink=CURRENT"]
    assert rig.events.of("track.alert") == []
    assert tracker.status.state is TrackState.DONE


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_reconnected_radio_on_another_frequency_is_retuned_not_followed(rig, fm_satellite, p):
    tracker, rig_radio = rig.tracker, rig.radio("rig")
    await tracker.start(fm_satellite, p)
    rig.clock.set(p.aos)
    await rig.tick_every_second(5)
    before = len(rig_radio.commands)

    rig_radio.turn_dial(Vfo.MAIN, 300_000)
    rig_radio.turn_dial(Vfo.SUB, -40_000)
    await power_cycle(rig, "rig")
    await rig.tick_every_second(1)

    status = tracker.status
    assert status.look is not None
    rr = status.look.range_rate_m_s
    assert (status.f_down_sat, status.f_up_sat) == (DOWN_HZ, UP_HZ)
    step = tracker._radio_step
    assert step is not None and step.last is not None
    assert step.last.intent is None
    assert rig_radio.commands[before:] == [
        "configure downlink=MAIN uplink=SUB",
        "set_mode MAIN FM",
        "set_mode SUB FM",
        "set_subtone 67.0",
        f"set_frequency MAIN {to_radio_downlink(DOWN_HZ, rr)}",
        f"set_frequency SUB {to_radio_uplink(UP_HZ, rr)}",
    ]
    assert rig.events.of("track.alert") == []


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_failed_reconfigure_alerts_once_and_rests_the_radio(rig, fm_satellite, p):
    tracker, rig_radio, sdr = rig.tracker, rig.radio("rig"), rig.radio("sdr")
    await tracker.start(fm_satellite, p)
    rig.clock.set(p.max_time)
    await rig.tick_every_second(5)
    configured = rig_radio.configure
    refusals = [CommandRejected("rig: sat mode refused")] * 2

    async def configure_twice_refused(assignment: Any) -> None:
        if refusals:
            raise refusals.pop()
        await configured(assignment)

    rig_radio.configure = configure_twice_refused
    rig_radio.turn_dial(Vfo.MAIN, 300_000)
    await power_cycle(rig, "rig")
    before, sdr_sends = len(rig_radio.commands), len(set_frequencies(sdr))

    await rig.tick_every_second(2 * int(RADIO_RETRY_S))
    alerts = [e["data"] for e in rig.events.of("track.alert")]
    assert alerts == [{"reason": "rig: sat mode refused", "device": "rig", "norad_id": 25544}]
    assert refusals == []
    assert rig_radio.commands[before:] == []
    assert len(set_frequencies(sdr)) > sdr_sends
    assert tracker.status.state is TrackState.TRACKING

    await rig.tick_every_second(1)
    assert rig_radio.commands[before] == "configure downlink=MAIN uplink=SUB"
    await rig.tick_every_second(30)
    assert any(c.startswith("set_frequency") for c in rig_radio.commands[before:])
    assert len(rig.events.of("track.alert")) == 1
    assert tracker.status.state is TrackState.TRACKING
    assert tracker.status.f_down_sat == DOWN_HZ


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_radio_removed_mid_pass_is_alerted_and_the_pass_goes_on(rig, fm_satellite, p):
    tracker = rig.tracker
    await tracker.start(fm_satellite, p)
    rig.clock.set(p.aos)
    await rig.tick_every_second(5)
    without_sdr = rig.settings.model_copy(
        update={"devices": [d for d in rig.settings.devices if d.name != "sdr"]}
    )
    candidate = Station(lambda: without_sdr, {"sim_radio": SimRadio}, {"sim": clocked(rig.clock)})
    await rig.station.replace_devices(candidate)
    rig.settings = without_sdr

    await rig.tick_every_second(60)

    alerts = [e["data"] for e in rig.events.of("track.alert")]
    assert [a["device"] for a in alerts] == ["sdr"]
    assert alerts[0]["reason"].startswith("sdr: unknown device 'sdr'; configured: [")
    assert tracker.status.state is TrackState.TRACKING
    assert tracker.status.look is not None
    expected = to_radio_downlink(DOWN_HZ, tracker.status.look.range_rate_m_s)
    main = await rig.radio("rig").get_frequency(Vfo.MAIN)
    assert abs(main - expected) <= FM_RETUNE_HZ


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_removed_primary_is_alerted_and_the_pass_goes_on(rig, fm_satellite, p):
    tracker = rig.tracker
    await tracker.start(fm_satellite, p)
    rig.clock.set(p.aos)
    await rig.tick_every_second(5)
    rig.station.devices = [s for s in rig.station.devices if s.name != "rig"]

    await rig.tick_every_second(30)

    alerts = [e["data"] for e in rig.events.of("track.alert")]
    assert [a["device"] for a in alerts] == ["rig"]
    assert tracker.status.state is TrackState.TRACKING
    assert tracker.status.command_count > 0


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_pass_without_transponder_tracks_rotator_only(rig, satellite, p):
    tracker = rig.tracker
    status = await tracker.start(satellite, p)
    assert (status.transponder_uuid, status.uplink, status.downlink) == (None, None, None)
    assert (status.followers, status.retune_count) == ([], 0)
    rig.clock.set(p.aos - LEAD)
    await rig.tick()
    rig.clock.set(p.aos)
    await rig.tick_every_second(30)

    status = tracker.status
    assert status.state is TrackState.TRACKING and status.command_count > 0
    assert (status.f_down_sat, status.f_up_sat, status.f_down_radio, status.f_up_radio) == (
        None,
        None,
        None,
        None,
    )
    assert all(rig.radio(n).commands == [] for n in ("rig", "sdr", "hf"))
    with pytest.raises(TrackIdle, match="no transponder"):
        tracker.set_dial(DOWN_HZ)
    await tracker.stop()
    record = (await rig.history.recent())[0]
    assert (record.transponder_uuid, record.retune_count) == (None, None)
    assert record.devices == {"rotator": ROTOR}


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_set_dial_and_calibration_apply_on_next_tick(rig, fm_satellite, p):
    tracker = rig.tracker
    with pytest.raises(TrackIdle, match="no track is running"):
        tracker.set_dial(DOWN_HZ)
    with pytest.raises(TrackIdle, match="no track is running"):
        tracker.set_calibration(Calibration(down_hz=100))
    await rig.to_prepositioning(fm_satellite, p)
    rr = rig.range_rate(fm_satellite)

    tracker.set_dial(DOWN_HZ + 1000)
    assert tracker.status.f_down_sat == DOWN_HZ
    await rig.tick()
    status = tracker.status
    assert (status.f_down_sat, status.f_up_sat) == (DOWN_HZ + 1000, UP_HZ + 1000)
    assert status.f_down_radio == to_radio_downlink(DOWN_HZ + 1000, rr)
    assert rig.radio("rig").commands[-2:] == [
        f"set_frequency MAIN {to_radio_downlink(DOWN_HZ + 1000, rr)}",
        f"set_frequency SUB {to_radio_uplink(UP_HZ + 1000, rr)}",
    ]

    tracker.set_calibration(Calibration(down_hz=700, up_hz=-600))
    assert tracker.status.f_down_radio == to_radio_downlink(DOWN_HZ + 1000, rr)
    await rig.tick()
    status = tracker.status
    assert status.f_down_radio == to_radio_downlink(DOWN_HZ + 1000, rr) + 700
    assert status.f_up_radio == to_radio_uplink(UP_HZ + 1000, rr) - 600
    assert rig.radio("rig").commands[-1] == f"set_frequency SUB {status.f_up_radio}"

    await tracker.stop()
    with pytest.raises(TrackIdle, match="no track is running"):
        tracker.set_dial(DOWN_HZ)


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_dial_more_than_50_khz_outside_the_downlink_is_refused(rig, fm_satellite, p):
    tracker = rig.tracker
    await rig.to_prepositioning(fm_satellite, p)
    for hz in (DOWN_HZ + 50_001, DOWN_HZ - 50_001):
        with pytest.raises(ConfigError) as info:
            tracker.set_dial(hz)
        assert info.value.field == "body.f_down_sat_hz"
    tracker.set_dial(DOWN_HZ - 50_000)
    await rig.tick()
    assert tracker.status.f_down_sat == DOWN_HZ - 50_000


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_dial_and_calibration_are_refused_once_the_pass_is_parking(rig, fm_satellite, p):
    tracker = rig.tracker
    await rig.to_prepositioning(fm_satellite, p)
    rig.clock.set(p.aos)
    await rig.tick()
    tracker.require_tuning()
    rig.clock.set(p.los)
    await rig.tick()
    assert tracker.status.state is TrackState.PARKING
    with pytest.raises(TrackIdle, match="the pass is over"):
        tracker.set_dial(DOWN_HZ)
    with pytest.raises(TrackIdle, match="the pass is over"):
        tracker.set_calibration(Calibration(down_hz=100))
    with pytest.raises(TrackIdle, match="the pass is over"):
        tracker.require_tuning()


@pytest.mark.parametrize(
    "settings", [make_settings(radios=True, doppler=DopplerConfig(tuning=TuningMode.OFF))]
)
async def test_tuning_off_leaves_the_radios_alone(rig, fm_satellite, p):
    tracker = rig.tracker
    await rig.to_prepositioning(fm_satellite, p)
    rig.clock.set(p.aos)
    await rig.tick_every_second(60)

    status = tracker.status
    assert status.state is TrackState.TRACKING and status.tuning is TuningMode.OFF
    assert status.f_down_radio is not None
    assert status.retune_count == 0
    assert all(rig.radio(n).commands == [] for n in ("rig", "sdr", "hf"))


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_doppler_settings_are_snapshotted_at_start(rig, fm_satellite, p):
    tracker = rig.tracker
    await tracker.start(fm_satellite, p)
    rig.settings = make_settings(radios=True, doppler=DopplerConfig(tuning=TuningMode.OFF))
    rig.clock.set(p.aos - LEAD)
    await rig.tick()
    assert tracker.status.tuning is TuningMode.FULL
    assert len(set_frequencies(rig.radio("rig"))) == 2


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_tuning_follows_the_settings_while_no_track_runs(rig, fm_satellite, p):
    tracker = rig.tracker
    assert tracker.status.tuning is TuningMode.FULL
    rig.settings = make_settings(radios=True, doppler=DopplerConfig(tuning=TuningMode.OFF))
    assert tracker.status.tuning is TuningMode.OFF
    await tracker.start(fm_satellite, p)
    rig.settings = make_settings(radios=True, doppler=DopplerConfig(tuning=TuningMode.FULL))
    assert tracker.status.tuning is TuningMode.OFF
    await tracker.stop()
    assert tracker.status.state is TrackState.ABORTED
    assert tracker.status.tuning is TuningMode.FULL


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_history_records_transponder_devices_and_retunes(rig, fm_satellite, p):
    tracker = rig.tracker
    await rig.to_prepositioning(fm_satellite, p)
    rig.clock.set(p.aos)
    await rig.tick_every_second(60)
    await tracker.stop()

    record = (await rig.history.recent())[0]
    assert record.transponder_uuid == "fm-1"
    assert record.devices == {
        "rotator": ROTOR,
        "uplink": "rig",
        "downlink": "rig",
        "follower:sdr": "sdr",
    }
    assert record.outcome == "aborted"
    assert record.retune_count == tracker.status.retune_count > 3


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_named_transponder_is_tracked(rig, elements, p):
    other = fm_transponder("fm-2", down_hz=437_800_000)
    satellite = make_satellite(elements, transponders=[fm_transponder(), other])
    await rig.tracker.start(satellite, p, transponder_uuid="fm-2")
    status = rig.tracker.status
    assert status.transponder_uuid == "fm-2"
    rig.clock.set(p.aos - LEAD)
    await rig.tick()
    assert rig.tracker.status.f_down_sat == 437_800_000
    assert (await rig.history.recent())[0].transponder_uuid == "fm-2"


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_unknown_transponder_is_a_key_error(rig, fm_satellite, p):
    with pytest.raises(KeyError, match="no transponder nope for satellite 25544"):
        await rig.tracker.start(fm_satellite, p, transponder_uuid="nope")
    assert rig.tracker.status.state is TrackState.IDLE


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_calibration_comes_from_the_transponder_override_else_the_satellite(
    rig, elements, observer, p
):
    config = SatelliteConfig(
        norad_id=25544,
        cal_down_hz=10,
        cal_up_hz=20,
        transponders=[TransponderOverride(uuid="fm-1", cal_down_hz=-5, retune_threshold_hz=5)],
    )
    satellite = make_satellite(elements, transponders=[fm_transponder()], config=config)
    track = await track_module.prepare_track(observer, rig.station, rig.settings, satellite, p)
    assert track.doppler is not None and track.radios is not None
    assert track.transponder == fm_transponder()
    assert track.doppler.calibration == Calibration(down_hz=-5, up_hz=20)
    first = track.doppler.tick(-1000.0, down_readback=None, up_readback=None)
    track.doppler.sent(first)
    six_hz_closer = -1000.0 - 6 / DOWN_HZ * 299_792_458
    nudged = track.doppler.tick(six_hz_closer, down_readback=None, up_readback=None)
    assert nudged.f_down_radio - first.f_down_radio == 6
    assert nudged.send_down


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_transponder_without_downlink_tracks_rotator_only(rig, elements, p):
    uplink_only = fm_transponder("up-1").model_copy(
        update={"downlink_low_hz": None, "downlink_high_hz": None}
    )
    satellite = make_satellite(elements, transponders=[uplink_only])
    await rig.to_prepositioning(satellite, p)
    status = rig.tracker.status
    assert (status.transponder_uuid, status.uplink, status.f_down_radio) == ("up-1", None, None)
    assert all(rig.radio(n).commands == [] for n in ("rig", "sdr", "hf"))
    record = (await rig.history.recent())[0]
    assert (record.transponder_uuid, record.devices) == ("up-1", {"rotator": ROTOR})


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_preposition_skips_radio_selection(rig, fm_satellite, p, monkeypatch):
    def broken_selection(*_: Any) -> None:
        raise AssertionError("radio selection is not needed to preposition")

    monkeypatch.setattr(rig.station, "selection_for", broken_selection)
    target = await rig.tracker.preposition(fm_satellite, p)
    assert target.azimuth_deg == pytest.approx(p.aos_azimuth_deg)
    assert all(rig.radio(n).commands == [] for n in ("rig", "sdr", "hf"))


TEN_METRE_UP_HZ = 29_410_000
TWO_METRE_DOWN_HZ = 145_910_000


def ten_metre_transponder() -> Transponder:
    return Transponder(
        uuid="lin-10m",
        norad_id=25544,
        description="10 m uplink linear",
        kind="transponder",
        uplink_low_hz=TEN_METRE_UP_HZ - 10_000,
        uplink_high_hz=TEN_METRE_UP_HZ + 10_000,
        downlink_low_hz=TWO_METRE_DOWN_HZ - 10_000,
        downlink_high_hz=TWO_METRE_DOWN_HZ + 10_000,
        uplink_mode="USB",
        downlink_mode="USB",
        inverting=False,
        baud=None,
        subtone_hz=None,
        callsign=None,
        status="active",
        source="test",
    )


class TuningCivRig(FakeCivRig):
    """A fake CI-V rig whose frequency reads answer what was last set on the selected VFO."""

    def __init__(self, address: int) -> None:
        super().__init__(address)
        self._selected = 0x00
        self._hz: dict[int, bytes] = {}

    def _default_reply(self, request: bytes) -> bytes:
        cmd = request[4]
        if cmd == 0x07:
            self._selected = request[5]
        elif cmd == 0x05:
            self._hz[self._selected] = request[5:10]
        elif cmd == 0x03:
            data = self._hz.get(self._selected, encode_frequency(TEN_METRE_UP_HZ))
            return bytes((0xFE, 0xFE, 0xE0, self.address, 0x03)) + data + b"\xfd"
        return super()._default_reply(request)


def civ_frames(*hex_frames: str) -> list[bytes]:
    return [bytes.fromhex(f"FEFE80E0{f}FD") for f in hex_frames]


def civ_set_hz(frame: bytes) -> int | None:
    return decode_frequency(frame[5:10]) if frame[4] == 0x05 else None


async def test_ic7410_uplink_without_satellite_mode_is_configured_and_tuned(
    clock, observer, elements, p, tmp_path
):
    civ = TuningCivRig(0x80)
    await civ.start()
    settings = Settings(
        devices=[
            DeviceConfig(name=ROTOR, driver="sim", roles=[Role.ROTATOR]),
            DeviceConfig(
                name="vhf",
                driver="sim_radio",
                roles=[Role.DOWNLINK],
                settings={"full_duplex": False, "coverage_mhz": [(144, 148)]},
            ),
            DeviceConfig(
                name="ic7410",
                driver="icom_civ",
                roles=[Role.UPLINK],
                settings={"port": civ.url, "model": "ic7410", "timeout_s": 0.2},
            ),
        ]
    )
    satellite = make_satellite(elements, transponders=[ten_metre_transponder()])
    try:
        radios: dict[str, type] = {"icom_civ": IcomCivRadio}
        async with started_rig(settings, clock, observer, tmp_path, radios=radios) as rig:
            status = await rig.tracker.start(satellite, p)
            assert (status.uplink, status.downlink) == ("ic7410", "vhf")
            civ.received.clear()
            rig.clock.set(p.aos - LEAD)
            await rig.tick()
            up = to_radio_uplink(TEN_METRE_UP_HZ, rig.range_rate(satellite))
            assert civ.received == civ_frames(
                "0700",
                "060101",
                "1A0600",
                "0700",
                "164200",
                "0700",
                "03",
                "0700",
                "05" + encode_frequency(up).hex(),
            )
            assert rig.radio("vhf").commands[:2] == [
                "configure downlink=CURRENT",
                "set_mode CURRENT USB",
            ]

            rig.clock.set(p.aos)
            await rig.tick_every_second(30)
            status = rig.tracker.status
            assert status.state is TrackState.TRACKING
            assert status.f_up_radio is not None
            sent = [hz for hz in map(civ_set_hz, civ.received) if hz is not None]
            assert len(sent) >= 2
            assert abs(sent[-1] - status.f_up_radio) <= RetuneThresholds().ssb_hz
            assert rig.events.of("track.alert") == []
            assert rig.station.supervisor("ic7410").health.state is DeviceState.CONNECTED
    finally:
        await civ.stop()


def data_transponder() -> Transponder:
    return fm_transponder("data-1").model_copy(
        update={"uplink_mode": "FSK", "downlink_mode": "BPSK", "subtone_hz": None}
    )


async def test_follower_lacking_the_data_mode_is_tuned_without_a_mode_command(
    clock, observer, elements, p, tmp_path
):
    daemon = FakeHamlibDaemon()
    daemon.accept_any_frequency = True
    daemon.replies.update({"AOS": "RPRT 0\n", "LOS": "RPRT 0\n"})
    await daemon.start()
    settings = Settings(
        devices=[
            DeviceConfig(name=ROTOR, driver="sim", roles=[Role.ROTATOR]),
            RADIOS[0],
            DeviceConfig(
                name="sdr",
                driver="hamlib_net",
                roles=[Role.DOWNLINK],
                settings={"port": daemon.port, "profile": "sdrpp", "coverage_mhz": [(430, 440)]},
            ),
        ]
    )
    satellite = make_satellite(elements, transponders=[data_transponder()])
    try:
        radios: dict[str, type] = {"hamlib_net": HamlibNetRadio}
        async with started_rig(settings, clock, observer, tmp_path, radios=radios) as rig:
            status = await rig.tracker.start(satellite, p)
            assert (status.downlink, status.followers) == ("rig", ["sdr"])
            rig.clock.set(p.aos - LEAD)
            await rig.tick()
            down = to_radio_downlink(DOWN_HZ, rig.range_rate(satellite))
            assert "set_mode MAIN DATA" in rig.radio("rig").commands
            assert daemon.received == [f"F {down}\n".encode()]

            rig.clock.set(p.aos)
            await rig.tick_every_second(10)
            assert len(daemon.received) > 2
            assert all(line.startswith(b"F ") for line in daemon.received if line != b"AOS\n")
            assert rig.events.of("track.alert") == []
    finally:
        await daemon.stop()


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_next_tick_waits_for_a_tick_that_began_after_the_call(rig, fm_satellite, p):
    await rig.to_prepositioning(fm_satellite, p)
    tracker = rig.tracker

    waiter = asyncio.ensure_future(tracker.next_tick(60))
    await asyncio.sleep(0)
    assert not waiter.done()
    await rig.tick()

    assert await waiter is True


@pytest.mark.parametrize("driver_cls", [Gated])
async def test_next_tick_skips_the_tick_already_running(rig, satellite, p):
    sim = rig.sim
    assert isinstance(sim, Gated)
    await rig.to_prepositioning(satellite, p)
    sim.gate, sim.entered = asyncio.Event(), asyncio.Event()
    running = asyncio.create_task(rig.tick())
    await sim.entered.wait()

    waiter = asyncio.create_task(rig.tracker.next_tick(60))
    await asyncio.sleep(0)
    sim.gate.set()
    await running
    for _ in range(5):
        await asyncio.sleep(0)
    assert not waiter.done()
    await rig.tick()

    assert await waiter is True


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_next_tick_gives_up_when_the_wait_runs_out(rig):
    async def instant(_: float) -> None:
        await asyncio.sleep(0)

    tracker = rig.make(sleep=instant)

    assert await tracker.next_tick(2) is False


def recordings(radio: SimRadio) -> list[str]:
    return [c for c in radio.commands if c.startswith("recording")]


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_aos_is_sent_when_tracking_begins_and_los_at_pass_end(rig, fm_satellite, p):
    tracker, rig_radio, sdr = rig.tracker, rig.radio("rig"), rig.radio("sdr")
    await tracker.start(fm_satellite, p)
    rig.clock.set(p.aos - LEAD)
    await rig.tick()
    await rig.tick_every_second(int(LEAD.total_seconds()) - 1)
    assert tracker.status.state is TrackState.PREPOSITIONING
    assert all(recordings(r) == [] for r in (rig_radio, sdr, rig.radio("hf")))

    await rig.tick_every_second(1)
    assert tracker.status.state is TrackState.TRACKING
    assert recordings(rig_radio) == ["recording on"]
    assert recordings(sdr) == ["recording on"]
    assert recordings(rig.radio("hf")) == []

    rig.clock.set(p.los - SECOND)
    await rig.tick()
    assert recordings(rig_radio) == ["recording on"]
    rig.clock.set(p.los)
    while tracker.status.state not in (TrackState.DONE, TrackState.ABORTED):
        await rig.tick_every_second(1)
    assert tracker.status.state is TrackState.DONE
    assert recordings(rig_radio) == ["recording on", "recording off"]
    assert recordings(sdr) == ["recording on", "recording off"]


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_aos_is_sent_once_when_the_track_starts_inside_the_pass(rig, fm_satellite, p):
    rig.clock.set(p.aos + SECOND)
    await rig.tracker.start(fm_satellite, p)
    await rig.tick_every_second(3)
    assert rig.tracker.status.state is TrackState.TRACKING
    assert recordings(rig.radio("sdr")) == ["recording on"]


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_los_follows_aos_on_stop(rig, fm_satellite, p):
    await rig.tracker.start(fm_satellite, p)
    rig.clock.set(p.aos)
    await rig.tick()
    await rig.tick_every_second(2)
    assert rig.tracker.status.state is TrackState.TRACKING
    await rig.tracker.stop()
    assert rig.tracker.status.state is TrackState.ABORTED
    assert recordings(rig.radio("sdr")) == ["recording on", "recording off"]
    assert recordings(rig.radio("rig")) == ["recording on", "recording off"]


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_no_los_without_aos(rig, fm_satellite, p):
    await rig.tracker.start(fm_satellite, p)
    rig.clock.set(p.los)
    await rig.tick()
    assert rig.tracker.status.reason == "pass over"
    assert all(recordings(rig.radio(n)) == [] for n in ("rig", "sdr", "hf"))


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_stop_while_prepositioning_sends_no_recording_commands(rig, fm_satellite, p):
    await rig.to_prepositioning(fm_satellite, p)
    await rig.tracker.stop()
    assert all(recordings(rig.radio(n)) == [] for n in ("rig", "sdr", "hf"))


@pytest.mark.parametrize(
    "settings", [make_settings(radios=True, doppler=DopplerConfig(tuning=TuningMode.OFF))]
)
async def test_tuning_off_sends_no_recording_commands(rig, fm_satellite, p):
    await rig.tracker.start(fm_satellite, p)
    rig.clock.set(p.aos)
    await rig.tick()
    await rig.tick_every_second(2)
    await rig.tracker.stop()
    assert all(rig.radio(n).commands == [] for n in ("rig", "sdr", "hf"))


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_recording_failure_alerts_once_and_does_not_stop_the_pass(rig, fm_satellite, p):
    sdr = rig.radio("sdr")

    async def broken(on: bool) -> None:
        raise OSError("link down")

    sdr.set_recording = broken
    await rig.tracker.start(fm_satellite, p)
    rig.clock.set(p.aos)
    await rig.tick()
    await rig.tick_every_second(3)
    assert rig.tracker.status.state is TrackState.TRACKING
    rig.clock.set(p.los)
    while rig.tracker.status.state not in (TrackState.DONE, TrackState.ABORTED):
        await rig.tick_every_second(1)
    assert rig.tracker.status.state is TrackState.DONE
    alerts = [e["data"] for e in rig.events.of("track.alert")]
    assert [a["device"] for a in alerts] == ["sdr"]
    assert recordings(rig.radio("rig")) == ["recording on", "recording off"]


@pytest.mark.parametrize("settings", [RADIO_SETTINGS])
async def test_aos_skips_a_radio_resting_after_a_failure(rig, fm_satellite, p):
    sdr = rig.radio("sdr")

    async def refuse(vfo: Vfo, hz: int) -> None:
        raise CommandRejected("refused")

    sdr.set_frequency = refuse
    await rig.tracker.start(fm_satellite, p)
    rig.clock.set(p.aos - timedelta(seconds=5))
    await rig.tick()
    rig.clock.set(p.aos)
    await rig.tick()
    assert rig.tracker.status.state is TrackState.TRACKING
    assert recordings(sdr) == []
    assert recordings(rig.radio("rig")) == ["recording on"]
