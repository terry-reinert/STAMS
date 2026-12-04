import asyncio
import struct
from datetime import UTC, datetime

import pytest

from stams.drivers.health import DeviceState
from stams.telemetry.base import RawFrame, TelemetrySource
from stams.telemetry.kiss import TIMESTAMP, encode
from stams.telemetry.kiss_tcp import KissTcpSettings, KissTcpSource
from tests.telemetry.fakes import FakeKissServer

NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)
STAMP = datetime(2026, 12, 4, 11, 59, 30, 250000, tzinfo=UTC)


@pytest.fixture
async def server():
    fake = FakeKissServer()
    await fake.start()
    yield fake
    await fake.stop()


def make_source(server: FakeKissServer, **overrides) -> KissTcpSource:
    settings = KissTcpSettings(host="127.0.0.1", port=server.port, **overrides)
    return KissTcpSource("decoder", settings, now=lambda: NOW)


async def connected(server: FakeKissServer) -> KissTcpSource:
    source = make_source(server)
    await source.connect()
    await server.wait_for_clients(1)
    return source


async def read(source: KissTcpSource) -> RawFrame:
    async with asyncio.timeout(2):
        return await source.read()


async def test_source_satisfies_the_protocol(server):
    assert isinstance(make_source(server), TelemetrySource)


async def test_data_frame_gets_the_preceding_timestamp(server):
    source = await connected(server)
    await server.send_frame(b"abc", timestamp=STAMP)
    assert await read(source) == RawFrame(received_at=STAMP, raw=b"abc")
    await source.close()


async def test_data_frame_without_timestamp_gets_now(server):
    source = await connected(server)
    await server.send_frame(b"abc")
    assert await read(source) == RawFrame(received_at=NOW, raw=b"abc")
    await source.close()


async def test_timestamp_applies_to_the_next_data_frame_only(server):
    source = await connected(server)
    await server.send_frame(b"one", timestamp=STAMP)
    await server.send_frame(b"two")
    assert (await read(source)).received_at == STAMP
    assert (await read(source)).received_at == NOW
    await source.close()


async def test_malformed_timestamp_is_ignored(server):
    source = await connected(server)
    await server.send(encode(TIMESTAMP, b"abc"))
    await server.send_frame(b"x")
    assert await read(source) == RawFrame(received_at=NOW, raw=b"x")
    await source.close()


async def test_other_commands_are_ignored(server):
    source = await connected(server)
    await server.send(encode(0x06, b"hardware"))
    await server.send_frame(b"data")
    assert await read(source) == RawFrame(received_at=NOW, raw=b"data")
    await source.close()


async def test_port_nibble_does_not_hide_a_data_frame(server):
    source = await connected(server)
    await server.send(encode(0x10, b"channel one"))
    assert (await read(source)).raw == b"channel one"
    await source.close()


async def test_frames_split_across_reads(server):
    source = await connected(server)
    wire = encode(0, b"split frame")
    await server.send(wire[:4])
    reading = asyncio.create_task(read(source))
    await asyncio.sleep(0.01)
    assert not reading.done()
    await server.send(wire[4:])
    assert (await reading).raw == b"split frame"
    await source.close()


async def test_several_frames_in_one_read_are_delivered_in_order(server):
    source = await connected(server)
    await server.send(encode(0, b"a") + encode(0, b"b") + encode(0, b"c"))
    assert [(await read(source)).raw for _ in range(3)] == [b"a", b"b", b"c"]
    await source.close()


async def test_eof_raises_connection_error_and_leaves_health_alone(server):
    source = await connected(server)
    await server.disconnect_clients()
    with pytest.raises(ConnectionError, match="decoder: decoder closed the connection"):
        await read(source)
    assert source.health().state is DeviceState.CONNECTED
    await source.close()


async def test_pending_timestamp_is_forgotten_on_reconnect(server):
    source = await connected(server)
    await server.send(encode(TIMESTAMP, struct.pack(">Q", round(STAMP.timestamp() * 1000))))
    await server.send(b"\xc0\x00par")
    await server.disconnect_clients()
    with pytest.raises(ConnectionError):
        await read(source)
    await source.close()
    await source.connect()
    await server.wait_for_clients(2)
    await server.send(b"tial\xc0")
    await server.send_frame(b"fresh")
    assert await read(source) == RawFrame(received_at=NOW, raw=b"fresh")
    await source.close()


async def test_connect_failure_sets_faulted_and_raises():
    quiet = FakeKissServer()
    await quiet.start()
    port = quiet.port
    await quiet.stop()
    source = KissTcpSource("decoder", KissTcpSettings(host="127.0.0.1", port=port))
    with pytest.raises(OSError):
        await source.connect()
    assert source.health().state is DeviceState.FAULTED
    assert source.health().message


async def test_connect_timeout(monkeypatch):
    async def never(*_args, **_kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(asyncio, "open_connection", never)
    source = KissTcpSource("decoder", KissTcpSettings(timeout_s=0.01))
    with pytest.raises(TimeoutError):
        await source.connect()
    assert source.health().state is DeviceState.FAULTED


async def test_connect_and_close_set_health(server):
    source = make_source(server)
    assert source.health().state is DeviceState.DISCONNECTED
    await source.connect()
    assert source.health().state is DeviceState.CONNECTED
    await source.close()
    assert source.health().state is DeviceState.DISCONNECTED


async def test_close_is_safe_when_never_connected(server):
    source = make_source(server)
    await source.close()
    assert source.health().state is DeviceState.DISCONNECTED


async def test_read_before_connect_raises_connection_error(server):
    with pytest.raises(ConnectionError, match="not connected"):
        await make_source(server).read()


async def test_read_can_be_cancelled(server):
    source = await connected(server)
    reading = asyncio.create_task(source.read())
    await asyncio.sleep(0.01)
    reading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reading
    await source.close()


async def test_last_value_counts_frames(server):
    source = await connected(server)
    await server.send_frame(b"1")
    await server.send_frame(b"2")
    await read(source)
    await read(source)
    assert source.health().last_value == "2 frames"
    assert source.health().state is DeviceState.CONNECTED
    await source.close()


def test_settings_reject_a_bad_port():
    with pytest.raises(ValueError):
        KissTcpSettings(port=0)


async def test_dropped_frames_are_logged_and_counted_in_health(server, caplog):
    source = await connected(server)
    with caplog.at_level("DEBUG", logger="stams.telemetry.kiss_tcp"):
        for _ in range(2):
            await server.send(b"\xc0\x00A\xdbZ\xc0")
            await server.send_frame(b"ok")
            await read(source)
    drops = [r for r in caplog.records if "dropped" in r.getMessage()]
    assert [r.levelname for r in drops] == ["WARNING", "DEBUG"]
    assert all("decoder" in r.getMessage() for r in drops)
    assert "(2 dropped)" in drops[1].getMessage()
    assert source.health().last_value == "2 frames, 2 dropped"
    await source.close()


async def test_warning_for_drops_repeats_after_reconnect(server, caplog):
    source = await connected(server)
    await server.send(b"\xc0\x00A\xdbZ\xc0")
    await server.send_frame(b"ok")
    await read(source)
    await source.close()
    await source.connect()
    await server.wait_for_clients(2)
    caplog.clear()
    with caplog.at_level("WARNING", logger="stams.telemetry.kiss_tcp"):
        await server.send(b"\xc0\x00A\xdbZ\xc0")
        await server.send_frame(b"ok")
        await read(source)
    assert len([r for r in caplog.records if r.levelname == "WARNING"]) == 1
    await source.close()


async def test_out_of_range_timestamp_is_ignored(server):
    source = await connected(server)
    await server.send(encode(TIMESTAMP, b"\xff" * 8))
    await server.send_frame(b"x")
    assert await read(source) == RawFrame(received_at=NOW, raw=b"x")
    await source.close()


async def test_close_timeout_still_leaves_health_disconnected(server, monkeypatch):
    source = make_source(server, timeout_s=0.01)
    await source.connect()

    async def never(_self):
        await asyncio.Event().wait()

    monkeypatch.setattr(asyncio.StreamWriter, "wait_closed", never)
    await source.close()
    assert source.health().state is DeviceState.DISCONNECTED


async def test_reconnect_after_a_stuck_close_still_connects(server, monkeypatch):
    source = make_source(server, timeout_s=0.01)
    await source.connect()

    async def never(_self):
        await asyncio.Event().wait()

    monkeypatch.setattr(asyncio.StreamWriter, "wait_closed", never)
    await source.connect()
    assert source.health().state is DeviceState.CONNECTED
    monkeypatch.undo()
    await source.close()


def test_wrong_settings_type_is_refused():
    with pytest.raises(TypeError, match="KissTcpSettings"):
        KissTcpSource("decoder", object())  # ty: ignore[invalid-argument-type]
