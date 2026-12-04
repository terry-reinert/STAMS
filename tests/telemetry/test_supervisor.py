"""Tests for the decoder supervisor."""

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any, ClassVar

import pytest
from pydantic import BaseModel

from stams.config import DecoderConfig
from stams.drivers.health import DeviceHealth, DeviceState
from stams.errors import ConfigError
from stams.telemetry.base import RawFrame
from stams.telemetry.kiss_tcp import KissTcpSource
from stams.telemetry.supervisor import DecoderSupervisor


class FakeSettings(BaseModel):
    connect_failures: int = 0
    timeout_s: float = 5.0


class ScriptedSource:
    """Delivers a script of frames and exceptions, then waits until cancelled."""

    settings_model = FakeSettings
    initial: ClassVar[list[Any]] = []

    def __init__(self, name: str, settings: BaseModel) -> None:
        assert isinstance(settings, FakeSettings)
        self.name = name
        self.failures_left = settings.connect_failures
        self.script = list(type(self).initial)
        self.connects = 0
        self.closes = 0
        self.cancelled = False
        self.reported: str | None = None

    async def connect(self) -> None:
        self.connects += 1
        if self.failures_left > 0:
            self.failures_left -= 1
            raise OSError("link down")

    async def close(self) -> None:
        self.closes += 1

    async def read(self) -> RawFrame:
        if not self.script:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled = True
                raise
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return RawFrame(received_at=datetime(2026, 12, 4, tzinfo=UTC), raw=item)

    def health(self) -> DeviceHealth:
        return DeviceHealth(state=DeviceState.CONNECTED, last_value=self.reported)


def make(script: list[Any] | None = None, failures: int = 0, **kwargs: Any) -> DecoderSupervisor:
    ScriptedSource.initial = script or []
    config = DecoderConfig(name="dec", driver="fake", settings={"connect_failures": failures})
    return DecoderSupervisor(config, ScriptedSource, index=0, **kwargs)


def source_of(sup: DecoderSupervisor) -> Any:
    return sup.source


async def wait_for(predicate: Any) -> None:
    async with asyncio.timeout(2):
        while not predicate():
            await asyncio.sleep(0)


class Recorder:
    def __init__(self) -> None:
        self.frames: list[tuple[str, bytes]] = []
        self.states: list[DeviceState] = []

    async def on_frame(self, name: str, frame: RawFrame) -> None:
        self.frames.append((name, frame.raw))

    def on_health(self, name: str, health: DeviceHealth) -> None:
        self.states.append(health.state)


async def test_supervisor_connects_reads_and_delivers_frames() -> None:
    sup = make([b"a", b"b"])
    rec = Recorder()
    sup.on_health(rec.on_health)
    sup.start(rec.on_frame)
    try:
        await wait_for(lambda: len(rec.frames) == 2)
        assert rec.frames == [("dec", b"a"), ("dec", b"b")]
        assert rec.states[:2] == [DeviceState.CONNECTING, DeviceState.CONNECTED]
        assert sup.health.state is DeviceState.CONNECTED
    finally:
        await sup.stop()


async def test_supervisor_reconnects_with_backoff_after_connect_failures() -> None:
    delays: list[float] = []

    async def sleep(delay: float) -> None:
        delays.append(delay)
        await asyncio.sleep(0)

    sup = make([b"x"], failures=4, backoff_s=(1, 2, 5), sleep=sleep)
    rec = Recorder()
    sup.start(rec.on_frame)
    try:
        await wait_for(lambda: len(rec.frames) == 1)
        assert delays == [1, 2, 5, 5]
        assert source_of(sup).connects == 5
    finally:
        await sup.stop()


async def test_supervisor_faults_closes_and_reconnects_when_read_fails() -> None:
    delays: list[float] = []

    async def sleep(delay: float) -> None:
        delays.append(delay)
        await asyncio.sleep(0)

    sup = make([b"a", ConnectionResetError("peer gone"), b"b"], sleep=sleep)
    rec = Recorder()
    sup.on_health(rec.on_health)
    sup.start(rec.on_frame)
    try:
        await wait_for(lambda: len(rec.frames) == 2)
        assert source_of(sup).closes == 1
        assert source_of(sup).connects == 2
        assert delays == [1]
        assert DeviceState.FAULTED in rec.states
    finally:
        await sup.stop()


async def test_last_value_adds_what_the_source_reports() -> None:
    sup = make([b"a"])
    source_of(sup).reported = "1 dropped"
    rec = Recorder()
    sup.start(rec.on_frame)
    try:
        await wait_for(lambda: sup.health.last_value == "1 frames, 1 dropped")
    finally:
        await sup.stop()


def script_each_connect(sup: DecoderSupervisor, scripts: Any) -> None:
    """Give every connect its own read script, from ``scripts(connect_number)``."""
    source = source_of(sup)
    original = source.connect
    connects = 0

    async def connect() -> None:
        nonlocal connects
        connects += 1
        source.script = scripts(connects)
        await original()

    source.connect = connect


async def delays_until(sup: DecoderSupervisor, delays: list[float], count: int) -> None:
    sup.start(Recorder().on_frame)
    try:
        await wait_for(lambda: len(delays) >= count)
    finally:
        await sup.stop()


async def test_accept_then_close_backs_off_like_a_refused_connect() -> None:
    delays: list[float] = []

    async def sleep(delay: float) -> None:
        delays.append(delay)
        await asyncio.sleep(0)

    sup = make(backoff_s=(1, 2, 5, 10), sleep=sleep)
    script_each_connect(sup, lambda _: [ConnectionResetError("closed")])
    await delays_until(sup, delays, 4)
    assert delays[:4] == [1, 2, 5, 10]


async def test_a_frame_read_resets_the_backoff() -> None:
    delays: list[float] = []

    async def sleep(delay: float) -> None:
        delays.append(delay)
        await asyncio.sleep(0)

    def scripts(connect: int) -> list[Any]:
        reset = ConnectionResetError("closed")
        return [b"frame", reset] if connect == 3 else [reset]

    sup = make(backoff_s=(1, 2, 5), sleep=sleep)
    script_each_connect(sup, scripts)
    await delays_until(sup, delays, 4)
    assert delays[:4] == [1, 2, 1, 2]


async def test_supervisor_counts_frames_in_last_value() -> None:
    sup = make([b"a", b"b", b"c"])
    rec = Recorder()
    sup.start(rec.on_frame)
    try:
        await wait_for(lambda: len(rec.frames) == 3)
        await wait_for(lambda: sup.health.last_value == "3 frames")
        assert sup.health.state is DeviceState.CONNECTED
    finally:
        await sup.stop()


async def test_a_frame_updates_last_value_without_a_health_callback() -> None:
    sup = make([b"a", b"b"])
    rec = Recorder()
    sup.on_health(rec.on_health)
    sup.start(rec.on_frame)
    try:
        await wait_for(lambda: sup.health.last_value == "2 frames")
        assert rec.states == [DeviceState.CONNECTING, DeviceState.CONNECTED]
    finally:
        await sup.stop()


async def test_restart_waits_for_a_successful_first_connect() -> None:
    sup = make()
    rec = Recorder()
    await sup.restart(rec.on_frame)
    try:
        assert sup.health.state is DeviceState.CONNECTED
    finally:
        await sup.stop()


async def test_restart_reports_a_faulted_first_connect() -> None:
    async def never(delay: float) -> None:
        await asyncio.Event().wait()

    sup = make(failures=1, sleep=never)
    rec = Recorder()
    await sup.restart(rec.on_frame)
    try:
        assert (sup.health.state, sup.health.message) == (DeviceState.FAULTED, "link down")
    finally:
        await sup.stop()


async def test_health_states_across_a_read_fault_have_no_duplicates() -> None:
    async def sleep(delay: float) -> None:
        await asyncio.sleep(0)

    sup = make([b"a", ConnectionResetError("gone"), b"b"], sleep=sleep)
    rec = Recorder()
    sup.on_health(rec.on_health)
    sup.start(rec.on_frame)
    try:
        await wait_for(lambda: len(rec.frames) == 2)
        assert rec.states == [
            DeviceState.CONNECTING,
            DeviceState.CONNECTED,
            DeviceState.FAULTED,
            DeviceState.CONNECTING,
            DeviceState.CONNECTED,
        ]
    finally:
        await sup.stop()


async def test_a_non_os_error_from_read_faults_and_reconnects(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def sleep(delay: float) -> None:
        await asyncio.sleep(0)

    sup = make([ValueError("garbled"), b"b"], sleep=sleep)
    rec = Recorder()
    sup.on_health(rec.on_health)
    with caplog.at_level(logging.ERROR, logger="stams.telemetry"):
        sup.start(rec.on_frame)
        try:
            await wait_for(lambda: len(rec.frames) == 1)
        finally:
            await sup.stop()
    assert DeviceState.FAULTED in rec.states
    assert "garbled" in caplog.text


async def test_restart_returns_when_the_first_connect_does_not_settle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("stams.telemetry.supervisor.RESTART_MARGIN_S", 0.0)
    config = DecoderConfig(name="dec", driver="fake", settings={"timeout_s": 0.05})
    ScriptedSource.initial = []
    sup = DecoderSupervisor(config, ScriptedSource, index=0)

    async def hang() -> None:
        await asyncio.Event().wait()

    source_of(sup).connect = hang
    async with asyncio.timeout(2):
        await sup.restart(Recorder().on_frame)
    try:
        assert sup.health.state is DeviceState.CONNECTING
    finally:
        await sup.stop()


async def test_supervisor_keeps_reading_when_the_callback_raises(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sup = make([b"bad", b"good"])
    seen: list[bytes] = []

    async def on_frame(name: str, frame: RawFrame) -> None:
        if frame.raw == b"bad":
            raise ValueError("disk full")
        seen.append(frame.raw)

    with caplog.at_level(logging.ERROR, logger="stams.telemetry"):
        sup.start(on_frame)
        try:
            await wait_for(lambda: seen == [b"good"])
        finally:
            await sup.stop()
    assert "disk full" in caplog.text
    assert source_of(sup).connects == 1


async def test_supervisor_stop_cancels_the_read_and_closes() -> None:
    sup = make()
    rec = Recorder()
    sup.start(rec.on_frame)
    await wait_for(lambda: sup.health.state is DeviceState.CONNECTED)
    await asyncio.sleep(0)
    await sup.stop()
    assert source_of(sup).cancelled
    assert source_of(sup).closes == 1
    assert sup.health.state is DeviceState.DISCONNECTED


async def test_supervisor_rejects_invalid_settings() -> None:
    config = DecoderConfig(name="dec", driver="kiss_tcp", settings={"port": "high"})
    with pytest.raises(ConfigError) as err:
        DecoderSupervisor(config, KissTcpSource, index=2)
    assert err.value.errors[0].field == "decoders[2].settings.port"


async def test_supervisor_start_twice_runs_one_loop() -> None:
    sup = make([b"a"])
    rec = Recorder()
    sup.start(rec.on_frame)
    sup.start(rec.on_frame)
    try:
        await wait_for(lambda: len(rec.frames) == 1)
        await asyncio.sleep(0)
        assert source_of(sup).connects == 1
        assert rec.frames == [("dec", b"a")]
    finally:
        await sup.stop()


async def test_supervisor_restart_reconnects() -> None:
    sup = make()
    rec = Recorder()
    sup.start(rec.on_frame)
    await wait_for(lambda: sup.health.state is DeviceState.CONNECTED)
    await sup.restart(rec.on_frame)
    try:
        assert sup.health.state is DeviceState.CONNECTED
        assert source_of(sup).connects == 2
    finally:
        await sup.stop()
