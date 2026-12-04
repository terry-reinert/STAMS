from datetime import UTC, datetime

import pytest

from stams.drivers.health import DeviceState
from stams.telemetry.base import TelemetrySource
from stams.telemetry.sim import SimTelemetrySettings, SimTelemetrySource

NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)


async def test_sim_source_emits_numbered_frames_after_sleeping():
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    source = SimTelemetrySource(
        "sim", SimTelemetrySettings(interval_s=2.5), sleep=sleep, now=lambda: NOW
    )
    assert isinstance(source, TelemetrySource)
    first = await source.read()
    second = await source.read()
    assert slept == [2.5, 2.5]
    assert first.raw.startswith(b"STAMS000001")
    assert second.raw.startswith(b"STAMS000002")
    assert len(first.raw) == 32
    assert first.raw[11:] == bytes(21)
    assert first.received_at == NOW


async def test_sim_source_length_is_configurable():
    async def sleep(_seconds: float) -> None:
        return None

    source = SimTelemetrySource("sim", SimTelemetrySettings(length=64), sleep=sleep)
    assert len((await source.read()).raw) == 64


async def test_sim_source_health_follows_connect_and_close():
    source = SimTelemetrySource("sim", SimTelemetrySettings())
    assert source.health().state is DeviceState.DISCONNECTED
    await source.connect()
    assert source.health().state is DeviceState.CONNECTED
    await source.close()
    assert source.health().state is DeviceState.DISCONNECTED


async def test_sim_source_truncates_the_label_to_a_short_length():
    async def sleep(_seconds: float) -> None:
        return None

    source = SimTelemetrySource("sim", SimTelemetrySettings(length=4), sleep=sleep)
    assert (await source.read()).raw == b"STAM"


def test_sim_source_refuses_other_settings():
    with pytest.raises(TypeError, match="SimTelemetrySettings"):
        SimTelemetrySource("sim", object())  # ty: ignore[invalid-argument-type]
