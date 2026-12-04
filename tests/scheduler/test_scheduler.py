"""Tests for the scheduler loop against a fake tracker, a real catalog, and a real history."""

import asyncio
import itertools
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import aiosqlite
import pytest

from stams.api.events import EventHub
from stams.catalog.catalog import Catalog
from stams.catalog.models import Satellite
from stams.catalog.omm import parse_omm_csv
from stams.catalog.store import CatalogStore
from stams.config import SatelliteConfig, SchedulerConfig, Settings, TuningMode
from stams.db import open_db
from stams.drivers.errors import CommandRejected
from stams.predict import passes as predict_passes
from stams.predict.observer import LocationUnset, Observer
from stams.predict.passes import Pass
from stams.scheduler.schedule import ScheduledPass, ScheduleStatus, pass_key
from stams.scheduler.scheduler import (
    PREDICT_RETRY_SECONDS,
    REPREDICT_SECONDS,
    PassNotInTable,
    Scheduler,
    ScheduleRejected,
)
from stams.tracker.history import PassHistory
from stams.tracker.status import TrackBusy, TrackOrigin, TrackState, TrackStatus
from tests.catalog.test_store import make_transponder
from tests.fake_sleep import BoundedSleep
from tests.scheduler.test_schedule import make_pass
from tests.tracker.test_tracker import FETCHED, FIXTURE, STATION, Events, FakeClock

ISS = 25544
SO50 = 27607
LEAD = timedelta(seconds=120)
SECOND = timedelta(seconds=1)
T0 = FETCHED
S = ScheduleStatus


def track_status(
    state: TrackState,
    p: Pass | None = None,
    pass_id: int | None = None,
    origin: TrackOrigin = TrackOrigin.MANUAL,
) -> TrackStatus:
    return TrackStatus(
        state=state,
        norad_id=p.norad_id if p else None,
        name=p.name if p else None,
        aos=p.aos if p else None,
        los=p.los if p else None,
        max_elevation_deg=p.max_elevation_deg if p else None,
        rotator=None,
        path_mode=None,
        crosses_stop=False,
        commanded=None,
        readback=None,
        look=None,
        command_count=0,
        reason=None,
        pass_id=pass_id,
        transponder_uuid=None,
        uplink=None,
        downlink=None,
        followers=[],
        f_down_sat=None,
        f_up_sat=None,
        f_down_radio=None,
        f_up_radio=None,
        retune_count=0,
        tuning=TuningMode.FULL,
        cal_down_hz=None,
        cal_up_hz=None,
        origin=origin,
    )


class FakeTracker:
    """A tracker that records starts and stops and can refuse a start."""

    def __init__(self, first_pass_id: int = 1) -> None:
        self.status = track_status(TrackState.IDLE)
        self.started: list[tuple[int, datetime, TrackOrigin]] = []
        self.stopped: list[str] = []
        self.busy = 0
        self.attempts = 0
        self.error: Exception | None = None
        self._ids = itertools.count(first_pass_id)

    async def start(
        self,
        satellite: Satellite,
        p: Pass,
        *,
        transponder_uuid: str | None = None,
        origin: TrackOrigin = TrackOrigin.MANUAL,
    ) -> TrackStatus:
        assert satellite.norad_id == p.norad_id
        self.attempts += 1
        if self.busy:
            self.busy -= 1
            raise TrackBusy
        if self.error is not None:
            raise self.error
        self.started.append((p.norad_id, p.aos, origin))
        self.status = track_status(TrackState.ARMED, p, next(self._ids), origin)
        return self.status

    async def stop(self, reason: str = "stopped by operator") -> None:
        self.stopped.append(reason)
        self.status = self.status.model_copy(update={"state": TrackState.ABORTED})

    def set_state(self, state: TrackState) -> None:
        self.status = self.status.model_copy(update={"state": state})


class FakePredict:
    """Counts predictions; returns canned passes when given, else predicts for real."""

    def __init__(self) -> None:
        self.calls = 0
        self.fail = 0
        self.fail_for: set[int] = set()
        self.canned: dict[int, list[Pass]] | None = None
        self.on_call: Callable[[], None] | None = None
        self._real = predict_passes.find_passes

    def __call__(
        self,
        observer: Observer,
        satellite: Satellite,
        start: datetime,
        horizon: timedelta,
        min_elevation_deg: float,
    ) -> list[Pass]:
        self.calls += 1
        if self.on_call is not None:
            self.on_call()
        if self.fail:
            self.fail -= 1
            raise RuntimeError("prediction failed")
        if satellite.norad_id in self.fail_for:
            raise RuntimeError(f"prediction failed for {satellite.norad_id}")
        if self.canned is None:
            return self._real(observer, satellite, start, horizon, min_elevation_deg)
        return list(self.canned.get(satellite.norad_id, []))


@dataclass
class Env:
    clock: FakeClock
    tracker: FakeTracker
    history: PassHistory
    events: Events
    predict: FakePredict
    holder: list[Settings]
    lock: asyncio.Lock
    make: Callable[..., Scheduler]
    scheduler: Scheduler

    def set_auto(self, auto: bool) -> None:
        settings = self.holder[0]
        scheduler = settings.scheduler.model_copy(update={"auto": auto})
        self.holder[0] = settings.model_copy(update={"scheduler": scheduler})

    def row(self, p: Pass) -> ScheduledPass:
        return next(r for r in self.scheduler.table if pass_key(r) == pass_key(p))

    def reasons(self) -> list[str]:
        return [e["data"]["reason"] for e in self.events.of("schedule.updated")]

    async def tick_at(self, when: datetime) -> None:
        self.clock.set(when)
        await self.scheduler.tick()

    async def skipped(self) -> list[tuple[int, datetime, str | None]]:
        return [
            (r.norad_id, r.aos, r.outcome_reason)
            for r in await self.history.recent()
            if r.outcome == "skipped"
        ]


def settings_with(*, auto: bool = True) -> Settings:
    return Settings(
        location=STATION,
        satellites=[SatelliteConfig(norad_id=ISS), SatelliteConfig(norad_id=SO50, priority=2)],
        scheduler=SchedulerConfig(auto=auto, lead_seconds=120, horizon_hours=24),
    )


@pytest.fixture
def predict(monkeypatch: pytest.MonkeyPatch) -> FakePredict:
    fake = FakePredict()
    monkeypatch.setattr(predict_passes, "find_passes", fake)
    return fake


async def seeded_store(db: aiosqlite.Connection) -> CatalogStore:
    store = CatalogStore(db)
    parsed, _ = parse_omm_csv(FIXTURE.read_text(), "fixture", FETCHED)
    await store.upsert_elements([e for e in parsed if e.norad_id in {ISS, SO50}], source="fixture")
    transponders = [make_transponder("iss-1", ISS), make_transponder("so50-1", SO50)]
    await store.upsert_transponders(transponders, source="catalog-a")
    return store


@pytest.fixture
async def env(tmp_path: Path, predict: FakePredict) -> AsyncIterator[Env]:
    db = await open_db(tmp_path / "stams.db")
    built: Env | None = None
    try:
        holder = [settings_with()]
        clock = FakeClock(T0)
        tracker = FakeTracker()
        hub = EventHub()
        history = PassHistory(db)
        lock = asyncio.Lock()
        observer = Observer.from_location(STATION)
        catalog = Catalog(await seeded_store(db), lambda: holder[0])

        def make(**overrides: Any) -> Scheduler:
            args: dict[str, Any] = {
                "catalog": catalog,
                "observer": lambda: observer,
                "tracker": lambda: tracker,
                "history": history,
                "events": hub,
                "settings": lambda: holder[0],
                "lock": lock,
                "now": clock.now,
            }
            return Scheduler(**(args | overrides))

        built = Env(clock, tracker, history, Events(hub), predict, holder, lock, make, make())
        yield built
    finally:
        if built is not None:
            await built.scheduler.stop()
        await db.close()


def iss(aos: datetime, minutes: float = 10, max_el: float = 40.0, **kw: bool) -> Pass:
    return make_pass(ISS, "ISS (ZARYA)", aos, minutes, max_el, **kw)


def so50(aos: datetime, minutes: float = 10, max_el: float = 40.0) -> Pass:
    return make_pass(SO50, "SO-50", aos, minutes, max_el)


def can(env: Env, *passes: Pass) -> None:
    canned: dict[int, list[Pass]] = {}
    for p in passes:
        canned.setdefault(p.norad_id, []).append(p)
    env.predict.canned = canned


async def test_first_tick_predicts_and_publishes(env):
    await env.scheduler.tick()
    table = env.scheduler.table
    assert table
    assert table == sorted(table, key=lambda r: (r.aos, r.norad_id))
    assert {r.norad_id for r in table} == {ISS, SO50}
    updates = env.events.of("schedule.updated")
    assert [e["data"]["reason"] for e in updates].count("predicted") == 1
    data = updates[0]["data"]
    assert data["reason"] == "predicted"
    assert data["count"] == len(table)
    next_pass = env.scheduler.next_pass
    assert next_pass is not None
    assert next_pass.status in {S.QUEUED, S.FORCED}
    assert data["next"] == next_pass.model_dump(mode="json")


async def test_queued_pass_starts_at_its_lead_time(env):
    await env.scheduler.tick()
    env.tracker.set_state(TrackState.DONE)
    env.tracker.started.clear()
    p = next(r for r in env.scheduler.table if r.status is S.QUEUED and r.aos - LEAD > T0)
    await env.tick_at(p.aos - LEAD - SECOND)
    assert env.tracker.started == []
    await env.tick_at(p.aos - LEAD)
    assert len(env.tracker.started) == 1
    norad_id, aos, origin = env.tracker.started[0]
    assert norad_id == p.norad_id
    assert abs(aos - p.aos) <= SECOND
    assert origin is TrackOrigin.SCHEDULER
    assert env.reasons()[-1] == f"started {p.name}"


async def test_auto_off_never_starts(env):
    p = iss(T0 + timedelta(hours=1))
    can(env, p)
    env.set_auto(False)
    await env.scheduler.tick()
    assert env.row(p).status is S.CANDIDATE
    assert env.row(p).reason == "auto off"
    for offset in (-LEAD, SECOND, timedelta(minutes=5)):
        await env.tick_at(p.aos + offset)
    assert env.tracker.started == []


async def test_forced_pass_starts_with_auto_off(env):
    p = iss(T0 + timedelta(hours=1))
    can(env, p)
    env.set_auto(False)
    await env.scheduler.tick()
    row = await env.scheduler.force(ISS, p.aos + timedelta(milliseconds=400), True)
    assert row.status is S.FORCED
    assert env.reasons()[-1] == "forced"
    await env.tick_at(p.aos - LEAD)
    assert env.tracker.started == [(ISS, p.aos, TrackOrigin.SCHEDULER)]


async def test_forced_pass_preempts_a_parking_automatic_pass(env):
    first = so50(T0 + timedelta(hours=1))
    forced = iss(first.los + timedelta(seconds=60))
    can(env, first, forced)
    await env.tick_at(first.aos - LEAD)
    assert env.tracker.started == [(SO50, first.aos, TrackOrigin.SCHEDULER)]
    env.tracker.set_state(TrackState.PARKING)
    await env.scheduler.force(ISS, forced.aos, True)
    await env.tick_at(forced.aos - LEAD)
    assert env.tracker.stopped == ["preempted by ISS (ZARYA)"]
    assert env.tracker.started[-1] == (ISS, forced.aos, TrackOrigin.SCHEDULER)
    assert env.row(first).status is S.DONE
    assert env.row(forced).status is S.RUNNING
    assert env.reasons()[-2:] == ["preempted SO-50", "started ISS (ZARYA)"]


async def test_running_forced_pass_is_not_preempted_by_a_later_forced_pass(env):
    rival = so50(T0 + timedelta(hours=1))
    p = iss(rival.aos + timedelta(seconds=60))
    can(env, p, rival)
    env.set_auto(False)
    await env.scheduler.tick()
    await env.scheduler.force(ISS, p.aos, True)
    await env.scheduler.force(SO50, rival.aos, True)
    await env.tick_at(rival.aos - LEAD)
    assert env.tracker.started == [(SO50, rival.aos, TrackOrigin.SCHEDULER)]
    await env.tick_at(p.aos - LEAD)
    await env.tick_at(p.aos)
    assert env.tracker.stopped == []
    assert len(env.tracker.started) == 1
    reason = "overlaps SO-50 (forced, earlier)"
    assert (env.row(p).status, env.row(p).reason) == (S.SKIPPED, reason)
    assert await env.skipped() == [(ISS, p.aos, reason)]


async def test_unforce_while_waiting_for_the_lock_does_not_preempt(env):
    first = so50(T0 + timedelta(hours=1))
    forced = iss(first.los + timedelta(seconds=60))
    can(env, first, forced)
    await env.tick_at(first.aos - LEAD)
    await env.scheduler.force(ISS, forced.aos, True)
    env.clock.set(forced.aos - LEAD)
    async with env.lock:
        tick = asyncio.create_task(env.scheduler.tick())
        for _ in range(20):
            await asyncio.sleep(0)
        assert not tick.done()
        await env.scheduler.force(ISS, forced.aos, False)
    async with asyncio.timeout(5):
        await tick
    assert env.tracker.stopped == []
    assert env.tracker.started == [(SO50, first.aos, TrackOrigin.SCHEDULER)]


async def test_forced_pass_waits_for_a_manual_track(env):
    manual = so50(T0 + timedelta(hours=1), minutes=30)
    forced = iss(manual.aos + timedelta(minutes=5))
    can(env, manual, forced)
    env.set_auto(False)
    await env.scheduler.tick()
    env.tracker.status = track_status(TrackState.TRACKING, manual, 99, TrackOrigin.MANUAL)
    await env.scheduler.force(ISS, forced.aos, True)
    for offset in (-LEAD, SECOND, timedelta(minutes=9)):
        await env.tick_at(forced.aos + offset)
    assert env.tracker.started == []
    assert env.row(forced).status is S.FORCED
    await env.tick_at(forced.los + SECOND)
    assert env.row(forced).status is S.SKIPPED
    assert env.row(forced).reason == "manual track in progress"
    assert await env.skipped() == [(ISS, forced.aos, "manual track in progress")]
    await env.tick_at(forced.los + 2 * SECOND)
    assert len(await env.skipped()) == 1


async def test_queued_pass_waits_for_a_busy_tracker_then_starts(env):
    p = iss(T0 + timedelta(hours=1))
    can(env, p)
    env.tracker.busy = 1
    await env.tick_at(p.aos - LEAD)
    assert env.tracker.started == []
    assert env.row(p).status is S.QUEUED
    await env.tick_at(p.aos - LEAD + SECOND)
    assert env.tracker.started == [(ISS, p.aos, TrackOrigin.SCHEDULER)]


async def test_skipped_pass_is_recorded_when_its_aos_arrives(env):
    loser = iss(T0 + timedelta(hours=1))
    winner = so50(loser.aos + timedelta(minutes=3))
    can(env, loser, winner)
    await env.scheduler.tick()
    reason = env.row(loser).reason
    assert env.row(loser).status is S.SKIPPED
    assert reason == "overlaps SO-50 (priority 2 > 0)"
    await env.tick_at(loser.aos - SECOND)
    assert await env.skipped() == []
    await env.tick_at(loser.aos)
    for _ in range(5):
        env.clock.advance(30)
        await env.scheduler.tick()
    assert await env.skipped() == [(ISS, loser.aos, reason)]


async def test_start_failure_marks_the_pass_skipped(env):
    p = iss(T0 + timedelta(hours=1))
    can(env, p)
    env.tracker.error = CommandRejected("rotator busy")
    await env.tick_at(p.aos - LEAD)
    assert env.row(p).status is S.SKIPPED
    assert env.row(p).reason == "rotator busy"
    assert await env.skipped() == [(ISS, p.aos, "rotator busy")]
    assert env.reasons()[-1] == "skipped ISS (ZARYA)"
    env.tracker.error = None
    await env.tick_at(p.aos)
    assert env.tracker.started == []
    assert len(await env.skipped()) == 1


async def test_unexpected_start_error_is_tried_once_and_recorded(env, caplog):
    p = iss(T0 + timedelta(hours=1))
    can(env, p)
    env.tracker.error = RuntimeError("database is locked")
    await env.tick_at(p.aos - LEAD)
    reason = "start failed: database is locked"
    assert (env.row(p).status, env.row(p).reason) == (S.SKIPPED, reason)
    assert await env.skipped() == [(ISS, p.aos, reason)]
    for _ in range(3):
        env.clock.advance(1)
        await env.scheduler.tick()
    assert env.tracker.attempts == 1
    assert len(await env.skipped()) == 1
    failures = [r for r in caplog.records if r.name == "stams.scheduler" and r.exc_info]
    assert len(failures) == 1


async def test_start_failure_survives_a_new_prediction(env):
    p = iss(T0 + timedelta(hours=1))
    can(env, p)
    env.tracker.error = CommandRejected("rotator busy")
    await env.tick_at(p.aos - LEAD)
    env.tracker.error = None
    shifted = iss(p.aos + 3 * SECOND)
    can(env, shifted)
    env.scheduler.invalidate("catalog")
    await env.tick_at(shifted.aos + SECOND)
    assert (env.row(shifted).status, env.row(shifted).reason) == (S.SKIPPED, "rotator busy")
    assert env.tracker.started == []
    assert len(await env.skipped()) == 1


async def test_forcing_a_pass_whose_start_failed_retries_it(env):
    p = iss(T0 + timedelta(hours=1))
    can(env, p)
    env.tracker.error = CommandRejected("rotator busy")
    await env.tick_at(p.aos - LEAD)
    assert env.row(p).status is S.SKIPPED
    env.tracker.error = None
    row = await env.scheduler.force(ISS, p.aos, True)
    assert row.status is S.FORCED
    await env.tick_at(p.aos - LEAD + SECOND)
    assert env.tracker.started == [(ISS, p.aos, TrackOrigin.SCHEDULER)]


async def test_forced_retry_that_fails_again_records_again(env):
    p = iss(T0 + timedelta(hours=1))
    can(env, p)
    env.tracker.error = CommandRejected("rotator busy")
    await env.tick_at(p.aos - LEAD)
    await env.scheduler.force(ISS, p.aos, True)
    env.tracker.error = CommandRejected("rotator jammed")
    await env.tick_at(p.aos - LEAD + SECOND)
    assert (env.row(p).status, env.row(p).reason) == (S.SKIPPED, "rotator jammed")
    assert sorted(r for _, _, r in await env.skipped()) == ["rotator busy", "rotator jammed"]


async def test_forced_retry_that_loses_an_overlap_records_again_at_its_aos(env):
    p = iss(T0 + timedelta(hours=1))
    rival = so50(p.aos - timedelta(seconds=60))
    can(env, p, rival)
    env.set_auto(False)
    await env.scheduler.tick()
    await env.scheduler.force(ISS, p.aos, True)
    env.tracker.error = CommandRejected("rotator busy")
    await env.tick_at(p.aos - LEAD)
    env.tracker.error = None
    await env.scheduler.force(ISS, p.aos, True)
    await env.scheduler.force(SO50, rival.aos, True)
    assert env.row(p).reason == "overlaps SO-50 (forced, earlier)"
    env.tracker.busy = 1000
    await env.tick_at(p.aos)
    assert env.tracker.started == []
    assert sorted(r or "" for n, _, r in await env.skipped() if n == ISS) == [
        "overlaps SO-50 (forced, earlier)",
        "rotator busy",
    ]


async def test_recorded_overlap_loser_stays_skipped_after_the_winner_ends(env):
    winner = so50(T0 + timedelta(hours=1))
    loser = iss(winner.aos + timedelta(minutes=3))
    can(env, winner, loser)
    await env.tick_at(winner.aos - LEAD)
    assert env.tracker.started == [(SO50, winner.aos, TrackOrigin.SCHEDULER)]
    await env.tick_at(loser.aos)
    reason = env.row(loser).reason
    assert reason == "overlaps SO-50 (running)"
    env.tracker.set_state(TrackState.DONE)
    await env.tick_at(loser.aos + SECOND)
    await env.tick_at(loser.aos + 2 * SECOND)
    assert (env.row(loser).status, env.row(loser).reason) == (S.SKIPPED, reason)
    assert len(env.tracker.started) == 1
    assert await env.skipped() == [(ISS, loser.aos, reason)]


async def test_recorded_overlap_loser_stays_skipped_across_a_new_prediction(env):
    winner = so50(T0 + timedelta(hours=1))
    loser = iss(winner.aos + timedelta(minutes=3))
    can(env, winner, loser)
    await env.tick_at(winner.aos - LEAD)
    await env.tick_at(loser.aos)
    env.tracker.set_state(TrackState.DONE)
    shifted = iss(loser.aos + 3 * SECOND)
    can(env, winner, shifted)
    env.scheduler.invalidate("catalog")
    await env.tick_at(loser.aos + SECOND)
    assert env.row(shifted).status is S.SKIPPED
    assert len(env.tracker.started) == 1


async def test_loser_is_queued_when_the_winner_start_fails_before_its_aos(env):
    winner = so50(T0 + timedelta(hours=1))
    loser = iss(winner.aos + timedelta(minutes=3))
    can(env, winner, loser)
    env.tracker.error = CommandRejected("rotator busy")
    await env.tick_at(winner.aos - LEAD)
    assert env.row(winner).status is S.SKIPPED
    assert env.row(loser).status is S.QUEUED
    env.tracker.error = None
    await env.tick_at(loser.aos - LEAD - SECOND)
    assert env.tracker.started == []
    await env.tick_at(loser.aos - LEAD)
    assert env.tracker.started == [(ISS, loser.aos, TrackOrigin.SCHEDULER)]


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (KeyError("no transponder t-9"), "no transponder t-9"),
        (LocationUnset(), "location is not set"),
    ],
)
async def test_start_failure_reason_reads_cleanly(env, error, reason):
    p = iss(T0 + timedelta(hours=1))
    can(env, p)
    env.tracker.error = error
    await env.tick_at(p.aos - LEAD)
    assert (env.row(p).status, env.row(p).reason) == (S.SKIPPED, reason)


async def test_queued_pass_is_not_started_after_its_los(env):
    p = iss(T0 + timedelta(minutes=5))
    can(env, p)
    env.tracker.busy = 1
    await env.tick_at(p.aos - LEAD)
    await env.tick_at(p.los)
    assert env.tracker.started == []


async def test_queued_pass_waits_for_an_automatic_track(env):
    first = so50(T0 + timedelta(hours=1))
    second = iss(first.los + LEAD)
    can(env, first, second)
    await env.tick_at(first.aos - LEAD)
    env.tracker.set_state(TrackState.PARKING)
    await env.tick_at(second.aos - LEAD)
    assert env.row(second).status is S.QUEUED
    assert env.tracker.stopped == []
    assert len(env.tracker.started) == 1
    env.tracker.set_state(TrackState.DONE)
    await env.tick_at(second.aos - LEAD + SECOND)
    assert env.tracker.started[-1] == (ISS, second.aos, TrackOrigin.SCHEDULER)


async def test_start_decision_waits_for_the_lock(env):
    p = iss(T0 + timedelta(minutes=10))
    can(env, p)
    await env.scheduler.tick()
    env.clock.set(p.aos - LEAD)
    async with env.lock:
        tick = asyncio.create_task(env.scheduler.tick())
        for _ in range(20):
            await asyncio.sleep(0)
        assert not tick.done()
        assert env.tracker.started == []
    async with asyncio.timeout(5):
        await tick
    assert env.tracker.started == [(ISS, p.aos, TrackOrigin.SCHEDULER)]


async def test_pass_over_while_waiting_for_the_lock_is_skipped(env):
    p = iss(T0 + timedelta(minutes=10))
    can(env, p)
    await env.scheduler.tick()
    env.clock.set(p.aos - LEAD)
    async with env.lock:
        tick = asyncio.create_task(env.scheduler.tick())
        for _ in range(20):
            await asyncio.sleep(0)
        assert not tick.done()
        env.clock.set(p.los)
    async with asyncio.timeout(5):
        await tick
    assert env.tracker.started == []
    assert (env.row(p).status, env.row(p).reason) == (S.SKIPPED, "pass over")
    assert await env.skipped() == [(ISS, p.aos, "pass over")]


async def test_forced_pass_stays_forced_when_prediction_shifts(env):
    p = iss(T0 + timedelta(hours=1))
    can(env, p)
    env.set_auto(False)
    await env.scheduler.tick()
    await env.scheduler.force(ISS, p.aos, True)
    shifted = iss(p.aos + 3 * SECOND)
    can(env, shifted)
    env.scheduler.invalidate("catalog")
    await env.scheduler.tick()
    assert env.row(shifted).status is S.FORCED


async def test_unforced_pass_held_by_a_manual_track_is_not_skipped(env):
    manual = so50(T0 + timedelta(hours=1), minutes=30)
    forced = iss(manual.aos + timedelta(minutes=5))
    can(env, manual, forced)
    env.set_auto(False)
    await env.scheduler.tick()
    env.tracker.status = track_status(TrackState.TRACKING, manual, 99, TrackOrigin.MANUAL)
    await env.scheduler.force(ISS, forced.aos, True)
    await env.tick_at(forced.aos)
    await env.scheduler.force(ISS, forced.aos, False)
    await env.tick_at(forced.aos + SECOND)
    await env.tick_at(forced.los + SECOND)
    assert env.row(forced).status is S.CANDIDATE
    assert await env.skipped() == []


async def test_running_pass_keeps_its_status_when_prediction_shifts(env):
    env.tracker = FakeTracker(first_pass_id=7)
    env.scheduler = env.make(tracker=lambda: env.tracker)
    p = iss(T0 + timedelta(hours=1))
    can(env, p)
    await env.tick_at(p.aos - LEAD)
    assert env.tracker.status.pass_id == 7
    shifted = iss(p.aos + 3 * SECOND)
    can(env, shifted)
    env.scheduler.invalidate("catalog")
    await env.tick_at(p.aos)
    assert [pass_key(r) for r in env.scheduler.table] == [pass_key(shifted)]
    assert env.row(shifted).status is S.RUNNING
    env.tracker.set_state(TrackState.DONE)
    await env.tick_at(p.aos + SECOND)
    assert env.row(shifted).status is S.DONE
    assert len(env.tracker.started) == 1


async def test_finished_pass_becomes_done_and_is_not_restarted(env):
    p = iss(T0 + timedelta(hours=1))
    can(env, p)
    await env.tick_at(p.aos - LEAD)
    assert env.row(p).status is S.RUNNING
    env.tracker.set_state(TrackState.DONE)
    await env.tick_at(p.aos - LEAD + SECOND)
    assert env.row(p).status is S.DONE
    for _ in range(3):
        env.clock.advance(60)
        await env.scheduler.tick()
    assert len(env.tracker.started) == 1


async def test_manual_track_of_a_table_pass_shows_running_then_done(env):
    p = iss(T0 + timedelta(hours=1))
    can(env, p)
    env.set_auto(False)
    await env.scheduler.tick()
    env.tracker.status = track_status(
        TrackState.TRACKING, p.model_copy(update={"aos": p.aos + SECOND / 2}), 5
    )
    await env.tick_at(T0 + timedelta(minutes=1))
    assert env.row(p).status is S.RUNNING
    assert env.reasons()[-1] == "tracker"
    env.tracker.set_state(TrackState.DONE)
    await env.tick_at(T0 + timedelta(minutes=2))
    assert env.row(p).status is S.DONE


async def test_manual_track_keeps_its_row_when_prediction_shifts(env):
    p = iss(T0 + timedelta(hours=1))
    can(env, p)
    await env.scheduler.tick()
    assert env.row(p).status is S.QUEUED
    env.tracker.status = track_status(TrackState.TRACKING, p, 5)
    await env.tick_at(p.aos - LEAD - 10 * SECOND)
    assert env.row(p).status is S.RUNNING
    shifted = iss(p.aos + 3 * SECOND)
    can(env, shifted)
    env.scheduler.invalidate("catalog")
    await env.tick_at(p.aos)
    assert [pass_key(r) for r in env.scheduler.table] == [pass_key(shifted)]
    assert env.row(shifted).status is S.RUNNING
    env.tracker.set_state(TrackState.ABORTED)
    await env.tick_at(p.aos + SECOND)
    assert env.row(shifted).status is S.DONE
    for _ in range(3):
        env.clock.advance(60)
        await env.scheduler.tick()
    assert env.tracker.attempts == 0
    assert await env.skipped() == []


async def test_force_unknown_pass_is_rejected(env):
    p = iss(T0 + timedelta(hours=1))
    can(env, p)
    await env.scheduler.tick()
    with pytest.raises(PassNotInTable, match="no such pass"):
        await env.scheduler.force(ISS, p.aos + 2 * SECOND, True)
    assert issubclass(PassNotInTable, ScheduleRejected)


async def test_force_untrackable_pass_is_rejected(env):
    p = iss(T0 + timedelta(hours=1), trackable=False)
    can(env, p)
    await env.scheduler.tick()
    with pytest.raises(ScheduleRejected, match="pass is not trackable"):
        await env.scheduler.force(ISS, p.aos, True)
    assert env.row(p).status is S.CANDIDATE


async def test_force_started_pass_is_rejected(env):
    p = iss(T0 + timedelta(hours=1))
    can(env, p)
    await env.tick_at(p.aos - LEAD)
    with pytest.raises(ScheduleRejected, match="pass already started"):
        await env.scheduler.force(ISS, p.aos, True)


async def test_force_recorded_overlap_loser_is_rejected(env):
    loser = iss(T0 + timedelta(hours=1))
    winner = so50(loser.aos + timedelta(minutes=3))
    can(env, loser, winner)
    await env.tick_at(loser.aos)
    assert await env.skipped() != []
    with pytest.raises(ScheduleRejected, match="pass already skipped"):
        await env.scheduler.force(ISS, loser.aos, True)
    row = await env.scheduler.force(ISS, loser.aos, False)
    assert (row.status, row.reason) == (S.SKIPPED, "overlaps SO-50 (priority 2 > 0)")


async def test_force_pass_past_its_los_is_rejected(env):
    p = iss(T0 + timedelta(minutes=5))
    can(env, p)
    env.set_auto(False)
    await env.scheduler.tick()
    env.clock.set(p.los)
    with pytest.raises(ScheduleRejected, match="pass over"):
        await env.scheduler.force(ISS, p.aos, True)
    row = await env.scheduler.force(ISS, p.aos, False)
    assert (row.status, row.reason) == (S.CANDIDATE, "auto off")


async def test_unforce_restores_resolution(env):
    p = iss(T0 + timedelta(hours=1))
    can(env, p)
    env.set_auto(False)
    await env.scheduler.tick()
    await env.scheduler.force(ISS, p.aos, True)
    row = await env.scheduler.force(ISS, p.aos, False)
    assert (row.status, row.reason) == (S.CANDIDATE, "auto off")
    assert env.reasons()[-2:] == ["forced", "unforced"]
    await env.tick_at(p.aos - LEAD)
    assert env.tracker.started == []


async def test_invalidate_repredicts_on_next_tick(env):
    can(env, iss(T0 + timedelta(hours=1)))
    await env.scheduler.tick()
    assert env.predict.calls == 2
    await env.scheduler.tick()
    assert env.predict.calls == 2
    env.set_auto(False)
    env.scheduler.invalidate("settings")
    await env.scheduler.tick()
    assert env.predict.calls == 4
    assert env.reasons() == ["predicted", "settings"]


async def test_invalidate_publishes_even_when_the_table_is_unchanged(env):
    can(env, iss(T0 + timedelta(hours=1)))
    await env.scheduler.tick()
    await env.scheduler.tick()
    assert env.reasons() == ["predicted"]
    env.scheduler.invalidate("catalog")
    await env.scheduler.tick()
    assert env.reasons() == ["predicted", "catalog"]
    await env.scheduler.tick()
    assert env.reasons() == ["predicted", "catalog"]


async def test_invalidate_publishes_after_a_whole_failure_is_retried(env):
    can(env, iss(T0 + timedelta(hours=1)))
    failures: list[Exception] = []
    observer = Observer.from_location(STATION)

    def flaky() -> Observer:
        if failures:
            raise failures.pop()
        return observer

    env.scheduler = env.make(observer=flaky)
    await env.scheduler.tick()
    env.scheduler.invalidate("settings")
    failures.append(RuntimeError("observer unavailable"))
    await env.scheduler.tick()
    assert env.reasons() == ["predicted"]
    env.clock.advance(PREDICT_RETRY_SECONDS)
    await env.scheduler.tick()
    assert env.reasons() == ["predicted", "settings"]
    env.clock.advance(PREDICT_RETRY_SECONDS)
    await env.scheduler.tick()
    assert env.reasons() == ["predicted", "settings"]


async def test_invalidate_publishes_once_when_one_satellite_fails(env):
    can(env, iss(T0 + timedelta(hours=1)), so50(T0 + timedelta(hours=3)))
    await env.scheduler.tick()
    env.scheduler.invalidate("catalog")
    env.predict.fail_for = {SO50}
    await env.scheduler.tick()
    assert env.reasons() == ["predicted", "catalog"]
    env.predict.fail_for = set()
    env.clock.advance(PREDICT_RETRY_SECONDS)
    calls = env.predict.calls
    await env.scheduler.tick()
    assert env.predict.calls == calls + 1
    assert env.reasons() == ["predicted", "catalog"]


async def test_invalidate_during_prediction_publishes_the_next_one_too(env):
    can(env, iss(T0 + timedelta(hours=1)))
    await env.scheduler.tick()
    env.scheduler.invalidate("settings")
    env.predict.on_call = lambda: env.scheduler.invalidate("catalog")
    await env.scheduler.tick()
    env.predict.on_call = None
    await env.scheduler.tick()
    assert env.reasons() == ["predicted", "settings", "catalog"]


async def test_invalidate_during_prediction_is_kept(env):
    can(env, iss(T0 + timedelta(hours=1)))
    env.predict.on_call = lambda: env.scheduler.invalidate("catalog")
    await env.scheduler.tick()
    env.predict.on_call = None
    await env.scheduler.tick()
    assert env.predict.calls == 4
    await env.scheduler.tick()
    assert env.predict.calls == 4


async def test_failed_prediction_keeps_the_table_and_retries_after_a_minute(env, caplog):
    p = iss(T0 + timedelta(minutes=10))
    can(env, p)
    await env.scheduler.tick()
    env.scheduler.invalidate("settings")
    env.predict.fail = 1
    failed_at = p.aos - LEAD
    with caplog.at_level(logging.ERROR, logger="stams.scheduler"):
        await env.tick_at(failed_at)
        assert env.tracker.started == [(ISS, p.aos, TrackOrigin.SCHEDULER)]
        calls = env.predict.calls
        await env.tick_at(failed_at + timedelta(seconds=PREDICT_RETRY_SECONDS - 1))
        assert env.predict.calls == calls
        await env.tick_at(failed_at + timedelta(seconds=PREDICT_RETRY_SECONDS))
        assert env.predict.calls == calls + 1
        await env.tick_at(failed_at + timedelta(seconds=2 * PREDICT_RETRY_SECONDS))
        assert env.predict.calls == calls + 1
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert errors[0].exc_info is not None


async def test_one_failing_satellite_keeps_the_others_and_is_retried(env, caplog):
    first = iss(T0 + timedelta(hours=1))
    second = so50(T0 + timedelta(hours=3))
    can(env, first, second)
    env.predict.fail_for = {SO50}
    with caplog.at_level(logging.ERROR, logger="stams.scheduler"):
        await env.scheduler.tick()
    assert [pass_key(r) for r in env.scheduler.table] == [pass_key(first)]
    assert "27607" in caplog.records[-1].getMessage()
    env.predict.fail_for = set()
    env.clock.advance(PREDICT_RETRY_SECONDS - 1)
    await env.scheduler.tick()
    assert env.predict.calls == 2
    env.clock.advance(1)
    await env.scheduler.tick()
    assert env.predict.calls == 3
    assert [pass_key(r) for r in env.scheduler.table] == [pass_key(first), pass_key(second)]


async def test_failed_satellite_keeps_its_previous_passes(env):
    p = so50(T0 + timedelta(hours=3))
    old = iss(T0 + timedelta(hours=1))
    can(env, old, p)
    await env.scheduler.tick()
    new = iss(old.aos + timedelta(hours=2))
    can(env, new, p)
    env.predict.fail_for = {SO50}
    env.scheduler.invalidate("catalog")
    await env.scheduler.tick()
    assert [pass_key(r) for r in env.scheduler.table] == [pass_key(new), pass_key(p)]
    assert env.row(p).status is S.QUEUED


async def test_failing_satellite_logs_once_per_streak(env, caplog):
    can(env, iss(T0 + timedelta(hours=1)), so50(T0 + timedelta(hours=3)))
    env.predict.fail_for = {SO50}
    with caplog.at_level(logging.DEBUG, logger="stams.scheduler"):
        await env.scheduler.tick()
        env.clock.advance(PREDICT_RETRY_SECONDS)
        await env.scheduler.tick()
        env.predict.fail_for = set()
        env.clock.advance(PREDICT_RETRY_SECONDS)
        await env.scheduler.tick()
    records = [r for r in caplog.records if "27607" in r.getMessage()]
    assert [r.levelno for r in records] == [logging.ERROR, logging.DEBUG, logging.INFO]
    assert records[0].exc_info is not None
    assert "recovered" in records[2].getMessage()


async def test_whole_prediction_failure_is_retried_after_a_minute(env):
    can(env, iss(T0 + timedelta(hours=1)))
    failures = [RuntimeError("observer unavailable")]
    observer = Observer.from_location(STATION)

    def flaky() -> Observer:
        if failures:
            raise failures.pop()
        return observer

    env.scheduler = env.make(observer=flaky)
    await env.scheduler.tick()
    assert env.scheduler.table == []
    env.clock.advance(PREDICT_RETRY_SECONDS)
    await env.scheduler.tick()
    assert len(env.scheduler.table) == 1


async def test_clock_stepped_back_still_repredicts(env):
    can(env, iss(T0 + timedelta(hours=3)))
    times = [T0]
    env.scheduler = env.make(now=lambda: times[0])
    await env.scheduler.tick()
    times[0] = T0 - timedelta(seconds=REPREDICT_SECONDS - 1)
    await env.scheduler.tick()
    assert env.predict.calls == 2
    times[0] = T0 - timedelta(seconds=REPREDICT_SECONDS)
    await env.scheduler.tick()
    assert env.predict.calls == 4


async def test_failed_skip_write_does_not_block_the_due_pass(env, caplog, monkeypatch):
    loser = iss(T0 + timedelta(hours=1))
    winner = so50(loser.aos + timedelta(minutes=3))
    can(env, loser, winner)
    await env.scheduler.tick()
    real_skip = env.history.skip
    failing = [True]

    async def flaky_skip(p: Pass, reason: str) -> int:
        if failing[0]:
            raise RuntimeError("database is locked")
        return await real_skip(p, reason)

    monkeypatch.setattr(env.history, "skip", flaky_skip)
    with caplog.at_level(logging.INFO, logger="stams.scheduler"):
        await env.tick_at(winner.aos - LEAD)
        assert env.tracker.started == [(SO50, winner.aos, TrackOrigin.SCHEDULER)]
        assert env.row(loser).status is S.SKIPPED
        failing[0] = False
        await env.tick_at(winner.aos - LEAD + timedelta(seconds=PREDICT_RETRY_SECONDS))
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert errors[0].exc_info is not None
    assert "recorded" in caplog.records[-1].getMessage()
    assert await env.skipped() == [(ISS, loser.aos, env.row(loser).reason)]


async def test_failed_skip_write_is_retried_once_a_minute(env, monkeypatch):
    loser = iss(T0 + timedelta(hours=1))
    winner = so50(loser.aos + timedelta(minutes=3))
    can(env, loser, winner)
    await env.scheduler.tick()
    attempts: list[datetime] = []

    async def failing_skip(p: Pass, reason: str) -> int:
        attempts.append(env.clock.now())
        raise RuntimeError("database is locked")

    monkeypatch.setattr(env.history, "skip", failing_skip)
    await env.tick_at(loser.aos)
    for _ in range(int(PREDICT_RETRY_SECONDS) - 1):
        env.clock.advance(1)
        await env.scheduler.tick()
    assert attempts == [loser.aos]
    env.clock.advance(1)
    await env.scheduler.tick()
    assert attempts == [loser.aos, loser.aos + timedelta(seconds=PREDICT_RETRY_SECONDS)]


async def test_unwritten_skip_dropped_by_a_prediction_is_logged(env, caplog, monkeypatch):
    p = iss(T0 + timedelta(hours=1))
    can(env, p)
    env.tracker.error = CommandRejected("rotator busy")

    async def failing_skip(q: Pass, reason: str) -> int:
        raise RuntimeError("disk full")

    monkeypatch.setattr(env.history, "skip", failing_skip)
    await env.tick_at(p.aos - LEAD)
    can(env)
    env.scheduler.invalidate("catalog")
    with caplog.at_level(logging.INFO, logger="stams.scheduler"):
        await env.tick_at(p.los)
    given_up = [r for r in caplog.records if "giving up" in r.getMessage()]
    assert [r.levelno for r in given_up] == [logging.INFO]
    assert env.scheduler.table == []


async def test_failed_start_skip_write_is_written_at_its_aos(env, monkeypatch):
    p = iss(T0 + timedelta(hours=1))
    can(env, p)
    env.tracker.error = CommandRejected("rotator busy")
    real_skip = env.history.skip
    failing = [True]

    async def flaky_skip(q: Pass, reason: str) -> int:
        if failing[0]:
            raise RuntimeError("disk full")
        return await real_skip(q, reason)

    monkeypatch.setattr(env.history, "skip", flaky_skip)
    await env.tick_at(p.aos - LEAD)
    assert env.row(p).status is S.SKIPPED
    failing[0] = False
    await env.tick_at(p.aos - SECOND)
    assert await env.skipped() == []
    await env.tick_at(p.aos)
    await env.tick_at(p.aos + SECOND)
    assert await env.skipped() == [(ISS, p.aos, "rotator busy")]
    assert env.tracker.attempts == 1


async def test_periodic_repredict_after_interval(env):
    can(env, iss(T0 + timedelta(hours=3)))
    await env.scheduler.tick()
    env.clock.advance(REPREDICT_SECONDS - 1)
    await env.scheduler.tick()
    assert env.predict.calls == 2
    env.clock.advance(1)
    await env.scheduler.tick()
    assert env.predict.calls == 4


async def test_tick_exception_does_not_stop_run(env, caplog):
    p = iss(T0 + timedelta(minutes=1))
    can(env, p)
    failures = [RuntimeError("tracker unavailable")]

    def tracker() -> FakeTracker:
        if failures:
            raise failures.pop()
        return env.tracker

    sleep = BoundedSleep(3)
    env.scheduler = env.make(sleep=sleep, tracker=tracker)
    with caplog.at_level(logging.ERROR, logger="stams.scheduler"):
        env.scheduler.start()
        async with asyncio.timeout(5):
            while sleep.calls <= 3:
                await asyncio.sleep(0)
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert [r.getMessage() for r in errors] == ["scheduler tick failed"]
    assert errors[0].exc_info is not None
    assert env.predict.calls == 2
    assert env.tracker.started == [(ISS, p.aos, TrackOrigin.SCHEDULER)]
    await env.scheduler.stop()
    await env.scheduler.stop()


async def test_stop_keeps_the_callers_cancellation(env):
    env.scheduler = env.make(sleep=BoundedSleep(0))
    env.scheduler.start()
    await asyncio.sleep(0)
    stopper = asyncio.create_task(env.scheduler.stop())
    await asyncio.sleep(0)
    assert not stopper.done()
    stopper.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stopper
    assert stopper.cancelled()


async def test_passes_past_los_leave_the_table(env):
    early = iss(T0 + timedelta(minutes=30))
    late = iss(T0 + timedelta(hours=3))
    can(env, early, late)
    env.set_auto(False)
    await env.scheduler.tick()
    assert [pass_key(r) for r in env.scheduler.table] == [pass_key(early), pass_key(late)]
    env.clock.set(early.los)
    env.scheduler.invalidate("catalog")
    await env.scheduler.tick()
    assert [pass_key(r) for r in env.scheduler.table] == [pass_key(late)]


async def test_prediction_does_not_take_the_lock(env):
    can(env, iss(T0 + timedelta(hours=1)))
    async with env.lock, asyncio.timeout(5):
        await env.scheduler.tick()
    assert env.scheduler.table


async def test_no_location_leaves_the_table_empty(env):
    can(env, iss(T0 + timedelta(hours=1)))
    env.scheduler = env.make(observer=lambda: None)
    await env.scheduler.tick()
    assert env.scheduler.table == []
    assert env.predict.calls == 0
