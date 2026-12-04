"""Cross-origin guard on state-changing requests and WebSocket handshakes."""

from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from stams.api.app import create_app
from stams.api.origin import allowed_host_names, origins_match
from tests.service_factory import parked_service

URL = "/api/v1/devices/rot/park"
MISMATCH = "does not match the station host"
ROT = """
[[devices]]
name = "rot"
driver = "sim"
roles = ["rotator"]

[[sources]]
name = "celestrak"
enabled = false
"""
REBOUND = {"Origin": "http://evil.example:8730", "Host": "evil.example:8730"}


def make_client(tmp_path: Path, bind_host: str, allowed: list[str]) -> Iterator[TestClient]:
    toml = f"[server]\nallowed_hosts = {allowed!r}\n".replace("'", '"')
    (tmp_path / "stams.toml").write_text(toml + ROT)
    app = create_app(parked_service(tmp_path), bind_host)
    with TestClient(app, base_url="http://station:8730", headers={"host": "station:8730"}) as c:
        yield c


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    yield from make_client(tmp_path, "station", [])


@pytest.fixture
def loopback_client(tmp_path: Path) -> Iterator[TestClient]:
    yield from make_client(tmp_path, "127.0.0.1", [])


def handshake_refusal(client: TestClient, headers: dict[str, str]) -> int:
    """Return the close code of a refused WebSocket handshake."""
    with (
        pytest.raises(WebSocketDisconnect) as refused,
        client.websocket_connect("/api/v1/events", headers=headers),
    ):
        pass
    return refused.value.code


def test_post_with_other_origin_is_refused(client: TestClient) -> None:
    response = client.post(URL, headers={"Origin": "http://evil.example"})
    assert response.status_code == 403
    assert MISMATCH in response.json()["detail"]


def test_post_with_other_port_is_refused(client: TestClient) -> None:
    response = client.post(URL, headers={"Origin": "http://station:5173"})
    assert response.status_code == 403


def test_post_with_null_origin_is_refused(client: TestClient) -> None:
    assert client.post(URL, headers={"Origin": "null"}).status_code == 403


def test_post_with_matching_origin_passes(client: TestClient) -> None:
    response = client.post(URL, headers={"Origin": "http://station:8730"})
    assert response.status_code == 204


def test_post_without_origin_passes(client: TestClient) -> None:
    assert client.post(URL).status_code == 204


def test_cross_site_fetch_without_origin_is_refused(client: TestClient) -> None:
    response = client.post(URL, headers={"Sec-Fetch-Site": "cross-site"})
    assert response.status_code == 403
    assert MISMATCH in response.json()["detail"]


def test_same_origin_fetch_without_origin_passes(client: TestClient) -> None:
    assert client.post(URL, headers={"Sec-Fetch-Site": "same-origin"}).status_code == 204


def test_origin_wins_over_fetch_site(client: TestClient) -> None:
    headers = {"Origin": "http://station:8730", "Sec-Fetch-Site": "cross-site"}
    assert client.post(URL, headers=headers).status_code == 204


def test_get_with_other_origin_passes(client: TestClient) -> None:
    response = client.get("/api/v1/devices", headers={"Origin": "http://evil.example"})
    assert response.status_code == 200


def test_delete_with_other_origin_is_refused(client: TestClient) -> None:
    response = client.delete("/api/v1/devices/rot", headers={"Origin": "http://evil.example"})
    assert response.status_code == 403


def test_websocket_with_other_origin_is_refused(client: TestClient) -> None:
    assert handshake_refusal(client, {"Origin": "http://evil.example"}) == 1008


def test_websocket_with_matching_origin_connects(client: TestClient) -> None:
    headers = {"Origin": "http://station:8730"}
    with client.websocket_connect("/api/v1/events", headers=headers) as ws:
        ws.send_json({"type": "ping"})
        assert ws.receive_json()["type"] == "pong"


def test_cross_site_websocket_without_origin_is_refused(client: TestClient) -> None:
    assert handshake_refusal(client, {"Sec-Fetch-Site": "cross-site"}) == 1008


def test_origin_scheme_may_differ(client: TestClient) -> None:
    response = client.post(URL, headers={"Origin": "https://station:8730"})
    assert response.status_code == 204


@pytest.mark.parametrize("host", ["STATION:8730", "station.:8730"])
def test_host_case_and_trailing_dot_are_accepted(client: TestClient, host: str) -> None:
    assert client.get("/api/v1/devices", headers={"Host": host}).status_code == 200


def test_rebound_post_is_refused(loopback_client: TestClient) -> None:
    response = loopback_client.post(URL, headers=REBOUND)
    assert response.status_code == 403
    assert "evil.example:8730" in response.json()["detail"]


def test_rebound_get_is_refused(loopback_client: TestClient) -> None:
    assert loopback_client.get("/api/v1/devices", headers=REBOUND).status_code == 403


def test_rebound_websocket_is_refused(loopback_client: TestClient) -> None:
    assert handshake_refusal(loopback_client, REBOUND) == 1008


@pytest.mark.parametrize("host", ["localhost:8730", "127.0.0.1:8730", "[::1]:8730"])
def test_loopback_hosts_pass_under_loopback_bind(loopback_client: TestClient, host: str) -> None:
    assert loopback_client.get("/api/v1/devices", headers={"Host": host}).status_code == 200


def test_host_from_allowed_hosts_passes(tmp_path: Path) -> None:
    for client in make_client(tmp_path, "127.0.0.1", ["Station.Lan"]):
        headers = {"Host": "station.lan:8730", "Origin": "http://station.lan:8730"}
        assert client.post(URL, headers=headers).status_code == 204
        assert client.get("/api/v1/devices", headers=REBOUND).status_code == 403


def test_wildcard_bind_without_allowed_hosts_accepts_any_host(tmp_path: Path) -> None:
    for client in make_client(tmp_path, "0.0.0.0", []):
        assert client.get("/api/v1/devices", headers=REBOUND).status_code == 200
        assert client.post(URL, headers=REBOUND).status_code == 204
        cross = {"Origin": "http://evil.example", "Host": "station:8730"}
        assert client.post(URL, headers=cross).status_code == 403


def test_wildcard_bind_with_allowed_hosts_restricts_hosts(tmp_path: Path) -> None:
    for client in make_client(tmp_path, "::", ["station"]):
        assert client.get("/api/v1/devices", headers=REBOUND).status_code == 403
        assert client.get("/api/v1/devices").status_code == 200


async def test_refusal_uses_error_body(api: httpx.AsyncClient) -> None:
    response = await api.post("/devices/rot/park", headers={"Origin": "http://evil.example"})
    assert response.status_code == 403
    assert set(response.json()) == {"detail"}


@pytest.mark.parametrize(
    ("origin", "host"),
    [
        ("http://station", "station:80"),
        ("https://station", "station:443"),
        ("http://station:80", "station"),
        ("http://STATION", "station"),
        ("http://[::1]:8730", "[::1]:8730"),
    ],
)
def test_default_ports_and_case_are_normalised(origin: str, host: str) -> None:
    assert origins_match(origin, host)


@pytest.mark.parametrize(
    ("origin", "host"),
    [
        ("http://station", "station:8730"),
        ("http://station:abc", "station"),
        ("http://station", "other"),
        ("http://station", ""),
        ("station", "station"),
    ],
)
def test_mismatches_are_detected(origin: str, host: str) -> None:
    assert not origins_match(origin, host)


@pytest.mark.parametrize("bind", ["::1", "[::1]"])
def test_ipv6_bind_allows_loopback_names_only(bind: str) -> None:
    assert allowed_host_names(bind, []) == {"localhost", "127.0.0.1", "::1"}


def test_lan_address_bind_adds_that_address() -> None:
    names = allowed_host_names("192.168.1.5", ["Station.lan."])
    assert names == {"localhost", "127.0.0.1", "::1", "192.168.1.5", "station.lan"}


def test_wildcard_bind_accepts_any_host_until_hosts_are_listed() -> None:
    assert allowed_host_names("0.0.0.0", []) is None
    assert allowed_host_names("::", ["station"]) == {"localhost", "127.0.0.1", "::1", "station"}


def test_allowed_hosts_change_applies_to_next_request(tmp_path: Path) -> None:
    (tmp_path / "stams.toml").write_text(ROT)
    service = parked_service(tmp_path)
    headers = {"Host": "station.lan:8730"}
    with TestClient(create_app(service), headers={"host": "localhost"}) as client:
        assert client.get("/api/v1/devices", headers=headers).status_code == 403
        server = service.settings.server.model_copy(update={"allowed_hosts": ["station.lan"]})
        service.settings = service.settings.model_copy(update={"server": server})
        assert client.get("/api/v1/devices", headers=headers).status_code == 200
