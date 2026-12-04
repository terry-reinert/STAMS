"""Tests for the gs232 driver, against a byte-exact fake controller on loopback."""

import asyncio
from importlib.metadata import entry_points

import pytest
import serialx
from pydantic import ValidationError

from stams.drivers.errors import CommandRejected
from stams.drivers.gs232 import Gs232Rotator, Gs232Settings
from stams.drivers.health import DeviceState
from stams.drivers.rotator import AzEl, Rotator
from tests.drivers.fakes import FakeSerialPeer

B_REPLY = b"AZ=123 EL=045\r\n"
A_REPLY = b"+0123+0045\r\n"


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


WAIT = 5.0  # long enough for the loopback peer to answer; never reached when it does
# Only valid where the peer is silent: a reply racing the next loop iteration could win.
EXPIRE = 0.0  # expires on the next loop iteration, for a wait the peer never answers


class Timeouts:
    """Stands in for ``asyncio.timeout`` with one scripted delay per call, in order.

    Each call records the delay the driver asked for and returns ``asyncio.timeout`` with
    the next scripted delay instead. A call beyond the schedule fails the test, so a
    change in how many waits the driver makes cannot silently shift which one expires.
    """

    def __init__(self, *schedule: float) -> None:
        self.delays: list[float] = []
        self._schedule = list(schedule)

    def __call__(self, delay: float) -> asyncio.Timeout:
        self.delays.append(delay)
        if len(self.delays) > len(self._schedule):
            raise AssertionError(f"timeout call {len(self.delays)} is beyond {self._schedule}")
        return asyncio.timeout(self._schedule[len(self.delays) - 1])


@pytest.fixture
async def peer():
    fake = FakeSerialPeer({b"C2\r": B_REPLY})
    await fake.start()
    yield fake
    await fake.stop()


SILENT_TIMEOUT_S = 0.05  # the delay a Timeouts stand-in is asked for; it never waits it


@pytest.fixture
def sleeps() -> Sleeps:
    return Sleeps()


def make_rotator(
    peer: FakeSerialPeer, sleeps: Sleeps, timeouts: Timeouts | None = None, **overrides
) -> Gs232Rotator:
    timeout_s = SILENT_TIMEOUT_S if timeouts else 5.0
    settings = Gs232Settings(port=peer.url, timeout_s=timeout_s, **overrides)
    if timeouts is None:
        return Gs232Rotator("rot", settings, sleep=sleeps)
    return Gs232Rotator("rot", settings, sleep=sleeps, timeout=timeouts)


async def connected(
    peer: FakeSerialPeer, sleeps: Sleeps, timeouts: Timeouts | None = None, **overrides
) -> Gs232Rotator:
    rotator = make_rotator(peer, sleeps, timeouts, **overrides)
    await rotator.connect()
    peer.received.clear()
    sleeps.calls.clear()
    return rotator


def test_satisfies_protocol_and_capabilities():
    rotator = Gs232Rotator("rot", Gs232Settings(port="/dev/null"))
    assert isinstance(rotator, Rotator)
    caps = rotator.capabilities
    assert (caps.az_min_deg, caps.az_max_deg) == (0, 450)
    assert (caps.el_min_deg, caps.el_max_deg) == (0, 180)
    assert caps.resolution_deg == 1.0
    assert not caps.has_park


def test_rejects_wrong_settings_type():
    with pytest.raises(TypeError):
        Gs232Rotator("rot", object())  # ty: ignore[invalid-argument-type]


def test_entry_point_registered():
    points = {ep.name: ep.value for ep in entry_points(group="stams.rotators")}
    assert points["gs232"] == "stams.drivers.gs232:Gs232Rotator"


async def test_connect_issues_one_c2_and_close_is_idempotent(peer, sleeps):
    rotator = make_rotator(peer, sleeps)
    await rotator.connect()
    assert rotator.health().state is DeviceState.CONNECTED
    assert rotator.health().last_value == "az=123 el=45"
    await rotator.close()
    await rotator.close()
    assert peer.received == [b"C2\r"]
    assert rotator.health().state is DeviceState.DISCONNECTED


async def test_connect_to_missing_port_raises_and_faults(sleeps):
    settings = Gs232Settings(port="/nonexistent/ttyUSB9", timeout_s=5.0)
    rotator = Gs232Rotator("rot", settings, sleep=sleeps)
    with pytest.raises(OSError):
        await rotator.connect()
    assert rotator.health().state is DeviceState.FAULTED


async def test_silent_c2_at_connect_raises_timeout_and_faults(sleeps):
    silent = FakeSerialPeer()
    await silent.start()
    timeouts = Timeouts(WAIT, EXPIRE)
    try:
        rotator = make_rotator(silent, sleeps, timeouts)
        with pytest.raises(TimeoutError):
            await rotator.connect()
        assert rotator.health().state is DeviceState.FAULTED
        assert timeouts.delays == [0.05, 0.05]
    finally:
        await silent.stop()


async def test_set_position_writes_rounded_zero_padded_command(peer, sleeps):
    peer.move_reply = b"\r"
    rotator = await connected(peer, sleeps)
    await rotator.set_position(AzEl(azimuth_deg=123.4, elevation_deg=45.4))
    await rotator.close()
    assert peer.received == [b"W123 045\r"]


async def test_set_position_rounds_to_nearest_whole_degree(peer, sleeps):
    peer.move_reply = b"\r"
    rotator = await connected(peer, sleeps)
    await rotator.set_position(AzEl(azimuth_deg=359.6, elevation_deg=0.4))
    await rotator.close()
    assert peer.received == [b"W360 000\r"]


async def test_set_position_succeeds_when_controller_is_silent(peer, sleeps):
    peer.move_reply = b""
    timeouts = Timeouts(WAIT, WAIT, EXPIRE)
    rotator = await connected(peer, sleeps, timeouts)
    await rotator.set_position(AzEl(azimuth_deg=10, elevation_deg=20))
    assert timeouts.delays == [0.05, 0.05, 0.05]
    await peer.wait_for_commands(1)
    await rotator.close()
    assert peer.received == [b"W010 020\r"]


async def test_set_position_rejects_when_controller_answers_question_mark(peer, sleeps):
    peer.move_reply = b"? >\r\n"
    rotator = await connected(peer, sleeps)
    with pytest.raises(CommandRejected):
        await rotator.set_position(AzEl(azimuth_deg=10, elevation_deg=20))
    assert rotator.health().state is DeviceState.CONNECTED
    await rotator.close()


@pytest.mark.parametrize(("az", "el"), [(450.6, 0), (-1, 0), (0, 180.6), (0, -0.6)])
async def test_out_of_range_target_is_rejected_before_any_write(peer, sleeps, az, el):
    rotator = await connected(peer, sleeps)
    with pytest.raises(CommandRejected):
        await rotator.set_position(AzEl(azimuth_deg=az, elevation_deg=el))
    await rotator.close()
    assert peer.received == []
    assert sleeps.calls == []


async def test_limits_follow_settings(peer, sleeps):
    rotator = await connected(peer, sleeps, az_max_deg=360, el_max_deg=90)
    with pytest.raises(CommandRejected):
        await rotator.set_position(AzEl(azimuth_deg=361, elevation_deg=0))
    with pytest.raises(CommandRejected):
        await rotator.set_position(AzEl(azimuth_deg=0, elevation_deg=91))
    await rotator.close()
    assert peer.received == []


async def test_get_position_variant_b(peer, sleeps):
    rotator = await connected(peer, sleeps)
    position = await rotator.get_position()
    await rotator.close()
    assert (position.azimuth_deg, position.elevation_deg) == (123, 45)
    assert peer.received == [b"C2\r"]


async def test_get_position_variant_a():
    fake = FakeSerialPeer({b"C2\r": A_REPLY})
    await fake.start()
    try:
        sleeps = Sleeps()
        rotator = await connected(fake, sleeps, variant="A")
        position = await rotator.get_position()
        await rotator.close()
        assert (position.azimuth_deg, position.elevation_deg) == (123, 45)
    finally:
        await fake.stop()


async def test_get_position_reads_overlap_azimuth(peer, sleeps):
    peer.replies[b"C2\r"] = b"AZ=450 EL=180\r\n"
    rotator = await connected(peer, sleeps)
    position = await rotator.get_position()
    await rotator.close()
    assert (position.azimuth_deg, position.elevation_deg) == (450, 180)


async def test_unparseable_position_raises_oserror_and_faults(peer, sleeps):
    rotator = await connected(peer, sleeps)
    peer.replies[b"C2\r"] = b"garbage\r\n"
    with pytest.raises(OSError, match="malformed"):
        await rotator.get_position()
    assert rotator.health().state is DeviceState.FAULTED
    await rotator.close()


async def test_variant_mismatch_is_unparseable(peer, sleeps):
    rotator = make_rotator(peer, sleeps, variant="A")
    with pytest.raises(OSError, match="malformed"):
        await rotator.connect()


async def test_silent_c2_raises_timeout(peer, sleeps):
    timeouts = Timeouts(WAIT, WAIT, EXPIRE)
    rotator = await connected(peer, sleeps, timeouts)
    peer.replies.clear()
    with pytest.raises(TimeoutError):
        await rotator.get_position()
    assert timeouts.delays == [0.05, 0.05, 0.05]
    assert rotator.health().state is DeviceState.FAULTED
    await rotator.close()


async def test_stop_writes_s(peer, sleeps):
    rotator = await connected(peer, sleeps)
    await rotator.stop()
    await peer.wait_for_commands(1)
    await rotator.close()
    assert peer.received == [b"S\r"]


async def test_park_moves_to_home(peer, sleeps):
    peer.move_reply = b"\r"
    rotator = await connected(peer, sleeps, home_az_deg=180, home_el_deg=5)
    target = await rotator.park()
    await rotator.close()
    assert peer.received == [b"W180 005\r"]
    assert target == AzEl(azimuth_deg=180, elevation_deg=5)


async def test_park_defaults_to_zero_zero(peer, sleeps):
    timeouts = Timeouts(WAIT, WAIT, EXPIRE)
    rotator = await connected(peer, sleeps, timeouts)
    target = await rotator.park()
    assert timeouts.delays == [0.05, 0.05, 0.05]
    await peer.wait_for_commands(1)
    await rotator.close()
    assert peer.received == [b"W000 000\r"]
    assert target == AzEl(azimuth_deg=0, elevation_deg=0)


async def test_fifty_ms_delay_follows_every_write(peer, sleeps):
    timeouts = Timeouts(WAIT, WAIT, WAIT, EXPIRE)
    rotator = make_rotator(peer, sleeps, timeouts)
    await rotator.connect()
    await rotator.get_position()
    await rotator.set_position(AzEl(azimuth_deg=1, elevation_deg=2))
    await rotator.stop()
    await peer.wait_for_commands(4)
    await rotator.close()
    assert timeouts.delays == [0.05, 0.05, 0.05, 0.05]
    assert sleeps.calls == [0.05, 0.05, 0.05, 0.05]
    assert peer.received == [b"C2\r", b"C2\r", b"W001 002\r", b"S\r"]


async def test_peer_closing_link_raises_connection_error(peer, sleeps):
    rotator = await connected(peer, sleeps)
    for writer in peer._writers:
        writer.close()
    with pytest.raises(OSError):
        await rotator.get_position()
    assert rotator.health().state is DeviceState.FAULTED
    await rotator.close()


async def test_operations_before_connect_raise_connection_error(peer, sleeps):
    rotator = make_rotator(peer, sleeps)
    with pytest.raises(ConnectionError):
        await rotator.stop()


async def test_set_position_rounds_exact_halves_like_python_round(peer, sleeps):
    peer.move_reply = b"\r"
    rotator = await connected(peer, sleeps)
    await rotator.set_position(AzEl(azimuth_deg=10.5, elevation_deg=11.5))
    await rotator.close()
    assert peer.received == [b"W010 012\r"]


@pytest.mark.parametrize("port", ["bogus://x", "socket://127.0.0.1:1"])
async def test_connect_failures_are_oserror_and_fault(sleeps, port):
    rotator = Gs232Rotator("rot", Gs232Settings(port=port, timeout_s=5.0), sleep=sleeps)
    with pytest.raises(OSError):
        await rotator.connect()
    assert rotator.health().state is DeviceState.FAULTED


async def test_late_reply_to_stop_does_not_answer_next_c2(peer, sleeps):
    peer.replies[b"S\r"] = b"AZ=001 EL=001\r\n"
    rotator = await connected(peer, sleeps)
    await rotator.stop()
    await peer.wait_for_commands(1)
    peer.replies[b"C2\r"] = b"AZ=200 EL=010\r\n"
    position = await rotator.get_position()
    await rotator.close()
    assert (position.azimuth_deg, position.elevation_deg) == (200, 10)


async def test_reconnect_after_fault_opens_a_fresh_link(peer, sleeps):
    timeouts = Timeouts(WAIT, WAIT, EXPIRE, WAIT, WAIT)
    rotator = await connected(peer, sleeps, timeouts)
    peer.replies.clear()
    with pytest.raises(TimeoutError):
        await rotator.get_position()
    await rotator.close()
    await peer.wait_for_commands(1)
    peer.replies[b"C2\r"] = B_REPLY
    peer.received.clear()
    await rotator.connect()
    await rotator.close()
    assert peer.received == [b"C2\r"]
    assert timeouts.delays == [0.05] * 5
    assert rotator.health().state is DeviceState.DISCONNECTED


async def test_connect_twice_closes_the_first_handle(peer, sleeps):
    rotator = make_rotator(peer, sleeps)
    await rotator.connect()
    await rotator.connect()
    await rotator.close()
    assert peer.received == [b"C2\r", b"C2\r"]


class FailingCloseSerial:
    """Stand-in serial handle whose close raises a serialx error."""

    async def close(self) -> None:
        raise serialx.SerialException("close failed")


async def test_close_failure_is_oserror_and_still_disconnects(peer, sleeps):
    rotator = await connected(peer, sleeps)
    real = rotator._serial
    rotator._serial = FailingCloseSerial()  # ty: ignore[invalid-assignment]
    with pytest.raises(OSError, match="close"):
        await rotator.close()
    assert rotator.health().state is DeviceState.DISCONNECTED
    await rotator.close()
    assert real is not None
    await real.close()


async def test_connect_keeps_original_error_when_close_also_fails(peer, sleeps, monkeypatch):
    peer.replies.clear()
    rotator = make_rotator(peer, sleeps, Timeouts(WAIT, EXPIRE))

    async def failing_close(self) -> None:
        raise serialx.SerialException("close failed")

    real_close = serialx.AsyncSerial.close
    monkeypatch.setattr(serialx.AsyncSerial, "close", failing_close)
    try:
        with pytest.raises(TimeoutError):
            await rotator.connect()
    finally:
        monkeypatch.setattr(serialx.AsyncSerial, "close", real_close)
    assert rotator.health().state is DeviceState.FAULTED


@pytest.mark.parametrize(
    ("field", "overrides"),
    [
        ("home_az_deg", {"az_max_deg": 360, "home_az_deg": 361}),
        ("home_az_deg", {"home_az_deg": -1}),
        ("home_el_deg", {"el_max_deg": 90, "home_el_deg": 91}),
        ("home_el_deg", {"home_el_deg": -1}),
    ],
)
def test_home_outside_limits_is_rejected(field, overrides):
    with pytest.raises(ValidationError) as info:
        Gs232Settings(port="/dev/null", **overrides)
    assert [error["loc"] for error in info.value.errors()] == [(field,)]


def test_home_at_the_limits_is_accepted():
    settings = Gs232Settings(
        port="/dev/null", az_max_deg=360, el_max_deg=90, home_az_deg=360, home_el_deg=90
    )
    assert (settings.home_az_deg, settings.home_el_deg) == (360, 90)
