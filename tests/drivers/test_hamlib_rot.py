"""Tests for the hamlib_rot driver, against a byte-exact fake rotctld."""

from importlib.metadata import entry_points

import pytest
from pydantic import ValidationError

from stams.drivers.errors import CommandRejected
from stams.drivers.hamlib_rot import HamlibRotator, HamlibRotSettings
from stams.drivers.health import DeviceState
from stams.drivers.rotator import AzEl, Rotator
from tests.drivers.fakes import FakeHamlibDaemon

GET_POS = "get_pos:\nAzimuth: 123.000000\nElevation: 45.000000\nRPRT 0\n"


@pytest.fixture
async def server():
    fake = FakeHamlibDaemon({"p": GET_POS})
    await fake.start()
    yield fake
    await fake.stop()


def make_rotator(server: FakeHamlibDaemon, **overrides) -> HamlibRotator:
    settings = HamlibRotSettings(port=server.port, timeout_s=5.0, **overrides)
    return HamlibRotator("rot", settings)


def test_satisfies_protocol_and_capabilities():
    rotator = HamlibRotator("rot", HamlibRotSettings())
    assert isinstance(rotator, Rotator)
    caps = rotator.capabilities
    assert (caps.az_min_deg, caps.az_max_deg) == (0, 450)
    assert (caps.el_min_deg, caps.el_max_deg) == (0, 180)
    assert caps.resolution_deg == 0.1
    assert caps.has_park


def test_rejects_wrong_settings_type():
    with pytest.raises(TypeError):
        HamlibRotator("rot", object())  # ty: ignore[invalid-argument-type]


async def test_connect_verifies_link_with_one_position_read(server):
    rotator = make_rotator(server)
    await rotator.connect()
    await rotator.close()
    assert server.received == [b"+p\n"]
    assert rotator.health().state is DeviceState.DISCONNECTED


async def test_connect_sets_connected_health_with_position(server):
    rotator = make_rotator(server)
    await rotator.connect()
    health = rotator.health()
    await rotator.close()
    assert health.state is DeviceState.CONNECTED
    assert health.last_value == "az=123.0 el=45.0"


async def test_get_position_parses_reply(server):
    rotator = make_rotator(server)
    await rotator.connect()
    pos = await rotator.get_position()
    await rotator.close()
    assert pos == AzEl(azimuth_deg=123.0, elevation_deg=45.0)


async def test_set_position_writes_one_decimal(server):
    server.replies["P 123.4 45.0"] = "set_pos: 123.4 45.0\nRPRT 0\n"
    rotator = make_rotator(server)
    await rotator.connect()
    await rotator.set_position(AzEl(azimuth_deg=123.4, elevation_deg=45))
    await rotator.close()
    assert server.received[-1] == b"+P 123.4 45.0\n"


async def test_stop_and_park_write_commands(server):
    server.replies["S"] = "stop:\nRPRT 0\n"
    server.replies["K"] = "park:\nRPRT 0\n"
    rotator = make_rotator(server)
    await rotator.connect()
    await rotator.stop()
    target = await rotator.park()
    await rotator.close()
    assert server.received[1:] == [b"+S\n", b"+K\n"]
    assert target is None


@pytest.mark.parametrize("code", [-11, -4])
async def test_park_unsupported_falls_back_to_home_position(server, code):
    server.replies["K"] = f"park:\nRPRT {code}\n"
    server.replies["P 0.0 0.0"] = "set_pos: 0.0 0.0\nRPRT 0\n"
    rotator = make_rotator(server)
    await rotator.connect()
    target = await rotator.park()
    await rotator.close()
    assert server.received[1:] == [b"+K\n", b"+P 0.0 0.0\n"]
    assert target == AzEl(azimuth_deg=0, elevation_deg=0)


async def test_park_fallback_uses_configured_home(server):
    server.replies["K"] = "park:\nRPRT -11\n"
    server.replies["P 180.0 90.0"] = "set_pos: 180.0 90.0\nRPRT 0\n"
    rotator = make_rotator(server, home_az_deg=180, home_el_deg=90)
    await rotator.connect()
    target = await rotator.park()
    await rotator.close()
    assert server.received[1:] == [b"+K\n", b"+P 180.0 90.0\n"]
    assert target == AzEl(azimuth_deg=180, elevation_deg=90)
    assert rotator.capabilities.has_park


async def test_park_to_home_skips_daemon_park_and_returns_home(server):
    server.replies["K"] = "park:\nRPRT 0\n"
    server.replies["P 180.0 90.0"] = "set_pos: 180.0 90.0\nRPRT 0\n"
    rotator = make_rotator(server, park_to_home=True, home_az_deg=180, home_el_deg=90)
    await rotator.connect()
    target = await rotator.park()
    await rotator.close()
    assert server.received[1:] == [b"+P 180.0 90.0\n"]
    assert target == AzEl(azimuth_deg=180, elevation_deg=90)


async def test_park_to_home_defaults_to_daemon_park(server):
    server.replies["K"] = "park:\nRPRT 0\n"
    rotator = make_rotator(server, home_az_deg=180, home_el_deg=90)
    await rotator.connect()
    target = await rotator.park()
    await rotator.close()
    assert server.received[1:] == [b"+K\n"]
    assert target is None


@pytest.mark.parametrize(("az", "el"), [(-0.1, 10), (450.1, 10), (10, -0.1), (10, 180.1)])
async def test_out_of_range_target_rejected_without_write(server, az, el):
    rotator = make_rotator(server)
    await rotator.connect()
    with pytest.raises(CommandRejected) as info:
        await rotator.set_position(AzEl(azimuth_deg=az, elevation_deg=el))
    await rotator.close()
    assert info.value.field is None
    assert server.received == [b"+p\n"]


async def test_range_follows_settings(server):
    rotator = make_rotator(server, az_max_deg=360)
    await rotator.connect()
    with pytest.raises(CommandRejected):
        await rotator.set_position(AzEl(azimuth_deg=361, elevation_deg=0))
    await rotator.close()


async def test_refused_command_keeps_connection_healthy(server):
    server.replies["P 10.0 10.0"] = "set_pos: 10.0 10.0\nRPRT -1\n"
    rotator = make_rotator(server)
    await rotator.connect()
    with pytest.raises(CommandRejected):
        await rotator.set_position(AzEl(azimuth_deg=10, elevation_deg=10))
    state = rotator.health().state
    await rotator.close()
    assert state is DeviceState.CONNECTED


async def test_link_fault_marks_health_faulted(server):
    rotator = make_rotator(server)
    await rotator.connect()
    server.close_without_rprt = True
    with pytest.raises(ConnectionError):
        await rotator.get_position()
    assert rotator.health().state is DeviceState.FAULTED
    await rotator.close()


async def test_silent_peer_raises_timeout(server):
    rotator = HamlibRotator("rot", HamlibRotSettings(port=server.port, timeout_s=0.05))
    await rotator.connect()
    server.silent = True
    with pytest.raises(TimeoutError):
        await rotator.get_position()
    await rotator.close()


async def test_malformed_position_reply_is_link_fault(server):
    server.replies["p"] = "get_pos:\nAzimuth: abc\nElevation: 1\nRPRT 0\n"
    rotator = make_rotator(server)
    with pytest.raises(OSError, match="rot: malformed position reply"):
        await rotator.connect()
    assert rotator.health().state is DeviceState.FAULTED


async def test_connect_failure_leaves_faulted_health(server):
    port = server.port
    await server.stop()
    rotator = HamlibRotator("rot", HamlibRotSettings(port=port, timeout_s=5.0))
    with pytest.raises(OSError):
        await rotator.connect()
    assert rotator.health().state is DeviceState.FAULTED


async def test_calls_before_connect_raise(server):
    rotator = make_rotator(server)
    with pytest.raises(ConnectionError):
        await rotator.get_position()


def test_entry_point_registered():
    points = {ep.name: ep.value for ep in entry_points(group="stams.rotators")}
    assert points["hamlib_rot"] == "stams.drivers.hamlib_rot:HamlibRotator"


async def test_rounding_to_wire_precision_happens_before_range_check(server):
    rotator = make_rotator(server, az_max_deg=359.99)
    await rotator.connect()
    with pytest.raises(CommandRejected):
        await rotator.set_position(AzEl(azimuth_deg=359.98, elevation_deg=0))
    await rotator.close()
    assert server.received == [b"+p\n"]


@pytest.mark.parametrize(
    ("field", "overrides"),
    [
        ("home_az_deg", {"az_max_deg": 360, "home_az_deg": 360.5}),
        ("home_az_deg", {"az_min_deg": -180, "home_az_deg": -180.5}),
        ("home_el_deg", {"el_max_deg": 90, "home_el_deg": 90.5}),
        ("home_el_deg", {"el_min_deg": 5, "home_el_deg": 0}),
    ],
)
def test_home_outside_limits_is_rejected(field, overrides):
    with pytest.raises(ValidationError) as info:
        HamlibRotSettings(**overrides)
    assert [error["loc"] for error in info.value.errors()] == [(field,)]


def test_home_at_the_limits_is_accepted():
    settings = HamlibRotSettings(
        az_min_deg=-180,
        az_max_deg=360,
        el_min_deg=5,
        el_max_deg=90,
        home_az_deg=-180,
        home_el_deg=90,
    )
    assert (settings.home_az_deg, settings.home_el_deg) == (-180, 90)
