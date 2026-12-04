"""Tests for the rotctld line client, against a byte-exact fake server."""

import pytest

from stams.drivers.errors import CommandRejected
from stams.drivers.hamlib_client import HamlibClient
from tests.drivers.fakes import FakeRotctld


@pytest.fixture
async def server():
    fake = FakeRotctld()
    await fake.start()
    yield fake
    await fake.stop()


async def make_client(server: FakeRotctld, timeout_s: float = 1.0) -> HamlibClient:
    client = HamlibClient("rot", "127.0.0.1", server.port, timeout_s)
    await client.connect()
    return client


async def test_request_writes_plus_prefixed_line_and_parses_keys(server):
    server.replies["p"] = "get_pos:\nAzimuth: 123.000000\nElevation: 45.000000\nRPRT 0\n"
    client = await make_client(server)
    reply = await client.request("p")
    await client.close()
    assert server.received == [b"+p\n"]
    assert reply == {"Azimuth": "123.000000", "Elevation": "45.000000"}


async def test_request_with_echoed_arguments_header_returns_empty_dict(server):
    server.replies["P 123.4 45.0"] = "set_pos: 123.4 45.0\nRPRT 0\n"
    client = await make_client(server)
    assert await client.request("P 123.4 45.0") == {}
    await client.close()
    assert server.received == [b"+P 123.4 45.0\n"]


@pytest.mark.parametrize("code", [-4, -11])
async def test_unsupported_codes_raise_not_implemented(server, code):
    server.replies["K"] = f"park:\nRPRT {code}\n"
    client = await make_client(server)
    with pytest.raises(NotImplementedError):
        await client.request("K")
    await client.close()


@pytest.mark.parametrize("code", [-5, -6, -8, -13, -14])
async def test_link_error_codes_raise_os_error(server, code):
    server.replies["p"] = f"get_pos:\nRPRT {code}\n"
    client = await make_client(server)
    with pytest.raises(OSError, match=f"rot: rotctld reported link error {code}"):
        await client.request("p")
    await client.close()


@pytest.mark.parametrize("code", [-1, -2, -9, -7])
async def test_other_codes_raise_command_rejected(server, code):
    server.replies["S"] = f"stop:\nRPRT {code}\n"
    client = await make_client(server)
    with pytest.raises(CommandRejected, match=rf"rot: S refused \(RPRT {code}\)"):
        await client.request("S")
    await client.close()


async def test_silent_peer_times_out(server):
    server.silent = True
    client = await make_client(server, timeout_s=0.05)
    with pytest.raises(TimeoutError):
        await client.request("p")
    await client.close()


async def test_eof_before_rprt_raises_connection_error(server):
    server.close_without_rprt = True
    client = await make_client(server)
    with pytest.raises(ConnectionError):
        await client.request("p")
    await client.close()


async def test_request_before_connect_raises_connection_error(server):
    client = HamlibClient("rot", "127.0.0.1", server.port, 1.0)
    with pytest.raises(ConnectionError, match="rot: not connected"):
        await client.request("p")


async def test_connect_to_closed_port_raises_os_error(server):
    port = server.port
    await server.stop()
    client = HamlibClient("rot", "127.0.0.1", port, 1.0)
    with pytest.raises(OSError):
        await client.connect()


async def test_close_is_idempotent(server):
    client = await make_client(server)
    await client.close()
    await client.close()
