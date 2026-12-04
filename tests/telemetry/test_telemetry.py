"""Tests for the telemetry component."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import aiosqlite
import pytest

from stams.api.events import EventHub
from stams.config import DecoderConfig, Settings
from stams.db import open_db
from stams.doppler.engine import TuningMode
from stams.drivers.health import DeviceState
from stams.errors import ConfigError
from stams.predict.passes import Pass
from stams.telemetry.base import RawFrame
from stams.telemetry.sim import SimTelemetrySource
from stams.telemetry.store import TelemetryStore
from stams.telemetry.supervisor import DecoderSupervisor
from stams.telemetry.telemetry import Telemetry, build_decoders
from stams.tracker.history import PassHistory
from stams.tracker.status import TrackState, TrackStatus

AOS = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
SOURCES = {"sim": SimTelemetrySource}


def status(
    state: TrackState, pass_id: int | None = None, norad_id: int | None = None
) -> TrackStatus:
    return TrackStatus(
        state=state,
        norad_id=norad_id,
        name=None,
        aos=None,
        los=None,
        max_elevation_deg=None,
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
    )


class Env:
    def __init__(self, db: aiosqlite.Connection) -> None:
        self.db = db
        self.current = status(TrackState.IDLE)
        self.events = EventHub()
        self.store = TelemetryStore(db)
        self.telemetry = Telemetry([], self.store, self.events, lambda: self.current)

    async def make_pass(self) -> int:
        p = Pass(
            norad_id=25544,
            name="ISS",
            aos=AOS,
            aos_azimuth_deg=1.0,
            max_time=AOS + timedelta(minutes=4),
            max_elevation_deg=20.0,
            max_azimuth_deg=2.0,
            los=AOS + timedelta(minutes=9),
            los_azimuth_deg=3.0,
            duration_s=540.0,
            stale=False,
            trackable=True,
            transponder_uuid=None,
        )
        return await PassHistory(self.db).skip(p, "test")


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    db = await open_db(tmp_path / "stams.db")
    try:
        yield Env(db)
    finally:
        await db.close()


def frame(raw: bytes = b"\x01\x02") -> RawFrame:
    return RawFrame(received_at=AOS, raw=raw)


def settings_with(*decoders: DecoderConfig) -> Settings:
    return Settings(decoders=list(decoders))


def sim(name: str, *, enabled: bool = True, interval_s: float = 3600.0) -> DecoderConfig:
    return DecoderConfig(
        name=name, driver="sim", enabled=enabled, settings={"interval_s": interval_s}
    )


@pytest.mark.parametrize("state", [TrackState.ARMED, TrackState.PARKING])
async def test_frame_during_armed_and_parking_is_filed_to_the_pass(
    env: Env, state: TrackState
) -> None:
    pass_id = await env.make_pass()
    env.current = status(state, pass_id=pass_id, norad_id=25544)
    await env.telemetry.on_frame("dec", frame())
    (record,) = await env.store.recent()
    assert (record.pass_id, record.norad_id, record.source) == (pass_id, 25544, "dec")


async def test_frame_while_idle_is_stored_without_a_pass(env: Env) -> None:
    env.current = status(TrackState.IDLE, pass_id=99, norad_id=25544)
    await env.telemetry.on_frame("dec", frame())
    (record,) = await env.store.recent()
    assert (record.pass_id, record.norad_id) == (None, None)


async def test_frame_is_published_as_telemetry_frame_event(env: Env) -> None:
    queue = env.events.subscribe()
    await env.telemetry.on_frame("dec", frame(b"\xab"))
    (record,) = await env.store.recent()
    event = queue.get_nowait()
    assert event["type"] == "telemetry.frame"
    assert event["data"] == record.model_dump(mode="json")


async def test_statuses_report_disabled_decoders_as_disconnected(env: Env) -> None:
    decoders = build_decoders(settings_with(sim("on"), sim("off", enabled=False)), SOURCES)
    env.telemetry.decoders = decoders
    await env.telemetry.start()
    try:
        async with asyncio.timeout(2):
            while decoders[0].health.state is not DeviceState.CONNECTED:
                await asyncio.sleep(0)
        on, off = env.telemetry.statuses()
        assert on.health.state is DeviceState.CONNECTED
        assert (off.health.state, off.health.message) == (DeviceState.DISCONNECTED, "disabled")
    finally:
        await env.telemetry.stop()


async def test_replace_decoders_keeps_unchanged_and_restarts_changed(env: Env) -> None:
    first = build_decoders(settings_with(sim("keep"), sim("change"), sim("drop")), SOURCES)
    env.telemetry.decoders = first
    seen: list[tuple[str, DeviceState]] = []
    env.telemetry.on_health(lambda name, health: seen.append((name, health.state)))
    await env.telemetry.start()
    try:
        async with asyncio.timeout(2):
            while any(d.health.state is not DeviceState.CONNECTED for d in first):
                await asyncio.sleep(0)
        candidate = build_decoders(
            settings_with(sim("keep"), sim("change", interval_s=7200.0), sim("new")), SOURCES
        )
        seen.clear()
        await env.telemetry.replace_decoders(candidate)
        keep, change, new = env.telemetry.decoders
        assert keep is first[0]
        assert change is candidate[1]
        assert first[1].health.state is DeviceState.DISCONNECTED
        assert first[2].health.state is DeviceState.DISCONNECTED
        async with asyncio.timeout(2):
            while change.health.state is not DeviceState.CONNECTED:
                await asyncio.sleep(0)
            while new.health.state is not DeviceState.CONNECTED:
                await asyncio.sleep(0)
        assert keep.health.state is DeviceState.CONNECTED
        assert ("keep", DeviceState.CONNECTING) not in seen
        assert ("new", DeviceState.CONNECTED) in seen
    finally:
        await env.telemetry.stop()


async def test_supervisor_lookup_unknown_name_raises_key_error(env: Env) -> None:
    env.telemetry.decoders = build_decoders(settings_with(sim("a")), SOURCES)
    assert env.telemetry.supervisor("a").name == "a"
    with pytest.raises(KeyError, match=r"unknown decoder 'b'; configured: \['a'\]"):
        env.telemetry.supervisor("b")


def test_build_decoders_rejects_unknown_driver() -> None:
    bad = DecoderConfig(name="x", driver="nope")
    with pytest.raises(ConfigError) as err:
        build_decoders(settings_with(bad), SOURCES)
    assert err.value.errors[0].field == "decoders[0].driver"


def test_build_decoders_includes_disabled_ones_unstarted() -> None:
    (decoder,) = build_decoders(settings_with(sim("off", enabled=False)), SOURCES)
    assert isinstance(decoder, DecoderSupervisor)
    assert decoder.health.state is DeviceState.DISCONNECTED
