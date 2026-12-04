"""Tests for the rotctld line client, against a byte-exact fake server."""

import pytest

from stams.drivers.errors import CommandRejected
from stams.drivers.hamlib_client import HamlibClient
from tests.drivers.fakes import FakeHamlibDaemon


@pytest.fixture
async def server():
    fake = FakeHamlibDaemon()
    await fake.start()
    yield fake
    await fake.stop()


@pytest.fixture
async def make_client(server):
    clients: list[HamlibClient] = []

    async def make(timeout_s: float = 1.0) -> HamlibClient:
        client = HamlibClient("rot", "127.0.0.1", server.port, timeout_s)
        clients.append(client)
        await client.connect()
        return client

    yield make
    for client in clients:
        await client.close()


async def test_request_writes_plus_prefixed_line_and_parses_keys(server, make_client):
    server.replies["p"] = "get_pos:\nAzimuth: 123.000000\nElevation: 45.000000\nRPRT 0\n"
    client = await make_client()
    reply = await client.request("p")
    assert server.received == [b"+p\n"]
    assert reply == {"get_pos": "", "Azimuth": "123.000000", "Elevation": "45.000000"}


async def test_request_keeps_echoed_header_as_a_key(server, make_client):
    server.replies["P 123.4 45.0"] = "set_pos: 123.4 45.0\nRPRT 0\n"
    client = await make_client()
    assert await client.request("P 123.4 45.0") == {"set_pos": "123.4 45.0"}
    assert server.received == [b"+P 123.4 45.0\n"]


async def test_space_separated_value_line_is_a_key(server, make_client):
    server.replies["\\chk_vfo"] = "chk_vfo:\nCHKVFO 1\nRPRT 0\n"
    client = await make_client()
    assert await client.request("\\chk_vfo") == {"chk_vfo": "", "CHKVFO": "1"}


async def test_lines_without_key_and_value_are_skipped(server, make_client):
    server.replies["\\dump_state"] = "dump_state:\n0\n\nRPRT 0\n"
    client = await make_client()
    assert await client.request("\\dump_state") == {"dump_state": ""}


@pytest.mark.parametrize("code", [-4, -11])
async def test_unsupported_codes_raise_not_implemented(server, make_client, code):
    server.replies["K"] = f"park:\nRPRT {code}\n"
    client = await make_client()
    with pytest.raises(NotImplementedError):
        await client.request("K")


@pytest.mark.parametrize("code", [-5, -6, -8, -13, -14])
async def test_link_error_codes_raise_os_error(server, make_client, code):
    server.replies["p"] = f"get_pos:\nRPRT {code}\n"
    client = await make_client()
    with pytest.raises(OSError, match=f"rot: daemon reported link error {code}"):
        await client.request("p")


@pytest.mark.parametrize("code", [-1, -2, -9, -7])
async def test_other_codes_raise_command_rejected(server, make_client, code):
    server.replies["S"] = f"stop:\nRPRT {code}\n"
    client = await make_client()
    with pytest.raises(CommandRejected, match=rf"rot: S refused \(RPRT {code}\)"):
        await client.request("S")


async def test_silent_peer_times_out(server, make_client):
    server.silent = True
    client = await make_client(timeout_s=0.05)
    with pytest.raises(TimeoutError):
        await client.request("p")


async def test_eof_before_rprt_raises_connection_error(server, make_client):
    server.close_without_rprt = True
    client = await make_client()
    with pytest.raises(ConnectionError):
        await client.request("p")


async def test_request_before_connect_raises_connection_error(server, make_client):
    client = HamlibClient("rot", "127.0.0.1", server.port, 1.0)
    with pytest.raises(ConnectionError, match="rot: not connected"):
        await client.request("p")


async def test_connect_to_closed_port_raises_os_error(server, make_client):
    port = server.port
    await server.stop()
    client = HamlibClient("rot", "127.0.0.1", port, 1.0)
    with pytest.raises(OSError):
        await client.connect()


async def test_close_is_idempotent(server, make_client):
    client = await make_client()
    await client.close()


async def test_crlf_line_endings_are_accepted(server, make_client):
    server.line_ending = "\r\n"
    server.replies["p"] = "get_pos:\nAzimuth: 1.5\nElevation: 2.5\nRPRT 0\n"
    client = await make_client()
    reply = await client.request("p")
    assert reply["Azimuth"] == "1.5"
    assert reply["Elevation"] == "2.5"


async def test_endless_junk_lines_hit_the_overall_timeout(server, make_client):
    server.stream_junk = True
    client = await make_client(timeout_s=0.1)
    with pytest.raises(TimeoutError):
        await client.request("p")


async def test_reconnect_replaces_previous_socket(server, make_client):
    client = await make_client()
    await client.connect()
    server.replies["p"] = "get_pos:\nRPRT 0\n"
    assert await client.request("p") == {"get_pos": ""}
