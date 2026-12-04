"""Tests for the telemetry frame and decoder routes."""

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from stams.service import Service
from stams.telemetry.base import RawFrame
from tests.api.conftest import SETTINGS

DECODERS = """
[[decoders]]
name = "d1"
driver = "sim"

[decoders.settings]
interval_s = 3600.0

[[decoders]]
name = "off"
driver = "kiss_tcp"
enabled = false
"""
T0 = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
def settings_toml() -> str:
    return SETTINGS + DECODERS


async def add_frames(service: Service, count: int) -> None:
    for value in range(count):
        frame = RawFrame(received_at=T0 + timedelta(seconds=value), raw=bytes([value]))
        await service.telemetry.on_frame("d1", frame)


async def test_get_telemetry_lists_newest_first(service: Service, api: httpx.AsyncClient) -> None:
    await add_frames(service, 3)
    response = await api.get("/telemetry", params={"limit": 2})
    assert response.status_code == 200
    body = response.json()
    assert [r["raw_hex"] for r in body] == ["02", "01"]
    assert body[0]["source"] == "d1"
    assert body[0]["length"] == 1
    assert body[0]["pass_id"] is None


async def test_get_telemetry_filters_by_pass(service: Service, api: httpx.AsyncClient) -> None:
    db = service._history_db
    assert db is not None
    cursor = await db.execute(
        "INSERT INTO passes (norad_id, name, aos, los) VALUES (25544, 'ISS', 'a', 'b')"
    )
    await db.commit()
    pass_id = cursor.lastrowid
    assert pass_id is not None
    await add_frames(service, 1)
    await db.execute(
        "INSERT INTO telemetry (pass_id, norad_id, source, received_at, raw) "
        "VALUES (?, 25544, 'd1', ?, ?)",
        (pass_id, T0.isoformat(), b"\xaa"),
    )
    await db.commit()
    body = (await api.get("/telemetry", params={"pass_id": pass_id})).json()
    assert [r["raw_hex"] for r in body] == ["aa"]
    assert body[0]["pass_id"] == pass_id
    assert body[0]["norad_id"] == 25544


@pytest.mark.parametrize("limit", [0, 501])
async def test_get_telemetry_limit_bounds(api: httpx.AsyncClient, limit: int) -> None:
    response = await api.get("/telemetry", params={"limit": limit})
    assert response.status_code == 422
    assert response.json()["detail"][0]["field"] == "query.limit"


async def test_get_telemetry_pass_id_must_be_positive(api: httpx.AsyncClient) -> None:
    response = await api.get("/telemetry", params={"pass_id": 0})
    assert response.status_code == 422
    assert response.json()["detail"][0]["field"] == "query.pass_id"


async def test_get_decoders_lists_config_and_health(api: httpx.AsyncClient) -> None:
    body = (await api.get("/decoders")).json()
    by_name = {d["config"]["name"]: d for d in body}
    assert set(by_name) == {"d1", "off"}
    assert by_name["d1"]["config"]["driver"] == "sim"
    assert by_name["d1"]["health"]["state"] == "connected"
    assert by_name["off"]["config"]["enabled"] is False
    assert by_name["off"]["health"]["state"] == "disconnected"
    assert by_name["off"]["health"]["message"] == "disabled"


async def test_post_decoder_test_reconnects(api: httpx.AsyncClient) -> None:
    response = await api.post("/decoders/d1/test")
    assert response.status_code == 200
    assert response.json()["config"]["name"] == "d1"
    assert response.json()["health"]["state"] == "connected"


async def test_post_decoder_test_unknown_is_404(api: httpx.AsyncClient) -> None:
    response = await api.post("/decoders/nope/test")
    assert response.status_code == 404
    assert "nope" in response.json()["detail"]


async def test_schema_decoders_lists_kiss_tcp_and_sim(api: httpx.AsyncClient) -> None:
    body = (await api.get("/schema/decoders")).json()
    assert set(body) == {"kiss_tcp", "sim"}
    assert "port" in body["kiss_tcp"]["properties"]
    assert "interval_s" in body["sim"]["properties"]


async def test_settings_patch_adds_a_decoder(service: Service, api: httpx.AsyncClient) -> None:
    queue = service.events.subscribe()
    decoders = [d.model_dump(mode="json") for d in service.settings.decoders]
    decoders.append(
        {"name": "d2", "driver": "sim", "enabled": True, "settings": {"interval_s": 3600.0}}
    )
    response = await api.patch("/settings", json={"decoders": decoders})
    assert response.status_code == 200
    names = [d["config"]["name"] for d in (await api.get("/decoders")).json()]
    assert names == ["d1", "off", "d2"]
    await asyncio.sleep(0)
    events = []
    while not queue.empty():
        events.append(queue.get_nowait())
    assert any(e["type"] == "decoder.health" and e["data"]["name"] == "d2" for e in events)
