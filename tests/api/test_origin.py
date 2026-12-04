"""Cross-origin guard on state-changing requests and WebSocket handshakes."""

from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from stams.api.app import create_app
from stams.api.origin import origins_match
from stams.service import Service

URL = "/api/v1/devices/rot/park"
MISMATCH = "does not match the station host"


@pytest.fixture
def client(tmp_path: Path, settings_toml: str) -> Iterator[TestClient]:
    (tmp_path / "stams.toml").write_text(settings_toml)
    with TestClient(create_app(Service(tmp_path)), base_url="http://station:8730") as client:
        yield client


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
    with pytest.raises(WebSocketDisconnect) as refused:
        headers = {"Origin": "http://evil.example", "Host": "station:8730"}
        with client.websocket_connect("/api/v1/events", headers=headers):
            pass
    assert refused.value.code == 1008


def test_websocket_with_matching_origin_connects(client: TestClient) -> None:
    headers = {"Origin": "http://station:8730", "Host": "station:8730"}
    with client.websocket_connect("/api/v1/events", headers=headers) as ws:
        ws.send_json({"type": "ping"})
        assert ws.receive_json()["type"] == "pong"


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
