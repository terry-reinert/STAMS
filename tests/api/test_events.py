"""Tests for the event hub."""

import asyncio
import logging
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocket, WebSocketDisconnect

from stams.api.app import create_app
from stams.api.events import QUEUE_SIZE, EventHub
from stams.service import Service
from tests.service_factory import parked_service


async def test_publish_reaches_every_subscriber() -> None:
    hub = EventHub()
    first, second = hub.subscribe(), hub.subscribe()
    hub.publish({"type": "x", "data": {}})
    for queue in (first, second):
        event = queue.get_nowait()
        assert event["type"] == "x"
        assert event["data"] == {}
        assert datetime.fromisoformat(event["time"]).utcoffset() == timedelta(0)


async def test_publish_keeps_an_existing_time() -> None:
    hub = EventHub()
    queue = hub.subscribe()
    hub.publish({"type": "x", "time": "2026-01-01T00:00:00+00:00", "data": {}})
    assert queue.get_nowait()["time"] == "2026-01-01T00:00:00+00:00"


async def test_publish_without_type_raises() -> None:
    with pytest.raises(ValueError, match="type"):
        EventHub().publish({"data": {}})


async def test_unsubscribed_queue_receives_nothing() -> None:
    hub = EventHub()
    queue = hub.subscribe()
    hub.unsubscribe(queue)
    hub.unsubscribe(queue)
    hub.publish({"type": "x", "data": {}})
    assert queue.empty()


async def test_full_queue_drops_with_warning_and_others_still_receive(
    caplog: pytest.LogCaptureFixture,
) -> None:
    hub = EventHub()
    slow, healthy = hub.subscribe(), hub.subscribe()
    for _ in range(QUEUE_SIZE):
        hub.publish({"type": "fill", "data": {}})
    healthy.get_nowait()
    with caplog.at_level(logging.WARNING, logger="stams.api"):
        hub.publish({"type": "late", "data": {}})
    assert slow.qsize() == QUEUE_SIZE
    assert "late" in caplog.text
    assert healthy.qsize() == QUEUE_SIZE


async def test_dropped_event_warning_is_logged_once_until_the_queue_drains(
    caplog: pytest.LogCaptureFixture,
) -> None:
    hub = EventHub()
    slow = hub.subscribe()
    for _ in range(QUEUE_SIZE):
        hub.publish({"type": "fill", "data": {}})

    def warnings() -> list[str]:
        return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]

    with caplog.at_level(logging.INFO, logger="stams.api"):
        for _ in range(10):
            hub.publish({"type": "late", "data": {}})
        assert len(warnings()) == 1
        slow.get_nowait()
        hub.publish({"type": "resumed", "data": {}})
        assert "resumed delivery after dropping 10 events" in caplog.text
        hub.publish({"type": "again", "data": {}})
    assert len(warnings()) == 2


def _drain(queue: asyncio.Queue[dict[str, Any]]) -> list[str]:
    types = []
    while not queue.empty():
        types.append(queue.get_nowait()["type"])
    return types


async def test_full_queue_of_ticks_makes_room_for_a_state_event() -> None:
    hub = EventHub()
    queue = hub.subscribe()
    for _ in range(QUEUE_SIZE):
        hub.publish({"type": "track.tick", "data": {}})
    hub.publish({"type": "track.state", "data": {}})
    types = _drain(queue)
    assert len(types) == QUEUE_SIZE
    assert types[-1] == "track.state"
    assert types.count("track.tick") == QUEUE_SIZE - 1


async def test_eviction_removes_the_oldest_tick_and_keeps_other_events_in_order() -> None:
    hub = EventHub()
    queue = hub.subscribe()
    hub.publish({"type": "track.alert", "data": {"i": 0}})
    for i in range(QUEUE_SIZE - 1):
        hub.publish({"type": "track.tick", "data": {"i": i}})
    hub.publish({"type": "track.state", "data": {"marker": "state"}})
    events = [queue.get_nowait() for _ in range(queue.qsize())]
    ticks = [e["data"]["i"] for e in events if e["type"] == "track.tick"]
    assert 0 not in ticks
    assert ticks[0] == 1
    assert events[0]["type"] == "track.alert"
    assert events[-1]["data"] == {"marker": "state"}


async def test_full_queue_without_ticks_still_drops_the_new_event() -> None:
    hub = EventHub()
    queue = hub.subscribe()
    for _ in range(QUEUE_SIZE):
        hub.publish({"type": "fill", "data": {}})
    hub.publish({"type": "track.state", "data": {}})
    assert _drain(queue) == ["fill"] * QUEUE_SIZE


async def test_tick_at_a_full_queue_is_dropped() -> None:
    hub = EventHub()
    queue = hub.subscribe()
    for _ in range(QUEUE_SIZE):
        hub.publish({"type": "track.state", "data": {}})
    hub.publish({"type": "track.tick", "data": {}})
    assert _drain(queue) == ["track.state"] * QUEUE_SIZE


async def test_a_frame_flood_never_drops_a_state_event() -> None:
    hub = EventHub()
    queue = hub.subscribe()
    for _ in range(QUEUE_SIZE * 2):
        hub.publish({"type": "telemetry.frame", "data": {}})
    hub.publish({"type": "track.state", "data": {}})
    for _ in range(QUEUE_SIZE * 2):
        hub.publish({"type": "telemetry.frame", "data": {}})
    hub.publish({"type": "track.alert", "data": {}})
    types = _drain(queue)
    assert len(types) == QUEUE_SIZE
    assert types.count("track.state") == 1
    assert types.count("track.alert") == 1


async def test_a_frame_is_dropped_when_the_queue_holds_only_other_events() -> None:
    hub = EventHub()
    queue = hub.subscribe()
    for _ in range(QUEUE_SIZE):
        hub.publish({"type": "track.state", "data": {}})
    hub.publish({"type": "telemetry.frame", "data": {}})
    assert _drain(queue) == ["track.state"] * QUEUE_SIZE


async def test_evicted_ticks_are_counted_in_the_drop_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    hub = EventHub()
    queue = hub.subscribe()
    for _ in range(QUEUE_SIZE):
        hub.publish({"type": "track.tick", "data": {}})
    with caplog.at_level(logging.INFO, logger="stams.api"):
        hub.publish({"type": "track.state", "data": {}})
        hub.publish({"type": "track.state", "data": {}})
        assert "track.tick" in caplog.text
        queue.get_nowait()
        queue.get_nowait()
        hub.publish({"type": "track.state", "data": {}})
    assert "resumed delivery after dropping 2 events" in caplog.text


SIM_DEVICE = """
[location]
name = "Boulder"
latitude = 40.015
longitude = -105.27
elevation_m = 1655.0

[[devices]]
name = "sim"
driver = "sim"
roles = ["uplink", "downlink"]

[[sources]]
name = "celestrak"
enabled = false
"""


def test_ws_receives_device_health_event(tmp_path: Path) -> None:
    (tmp_path / "stams.toml").write_text(SIM_DEVICE)
    service = parked_service(tmp_path)
    with TestClient(
        create_app(service), base_url="http://localhost", headers={"host": "localhost"}
    ) as client:
        assert service.started
        with client.websocket_connect("/api/v1/events") as ws:
            ws.send_text("not json")
            ws.send_json({"type": "unknown"})
            ws.send_json({"type": "ping"})
            pong = ws.receive_json()
            assert pong["type"] == "pong"
            datetime.fromisoformat(pong["time"])

            assert client.post("/api/v1/devices/sim/test").status_code == 200
            states = []
            while len(states) < 3:
                event = ws.receive_json()
                assert event["type"] == "device.health"
                assert event["data"]["name"] == "sim"
                datetime.fromisoformat(event["time"])
                states.append(event["data"]["state"])
            assert states == ["disconnected", "connecting", "connected"]

            assert client.patch("/api/v1/settings", json={"tick_rate_hz": 2}).status_code == 200
            event = ws.receive_json()
            assert (event["type"], event["data"]) == (
                "settings.changed",
                {"changed": ["tick_rate_hz"]},
            )
    assert not service.started


def test_websocket_disconnect_unsubscribes(tmp_path: Path) -> None:
    (tmp_path / "stams.toml").write_text(SIM_DEVICE)
    service = parked_service(tmp_path)
    with TestClient(
        create_app(service), base_url="http://localhost", headers={"host": "localhost"}
    ) as client:
        with client.websocket_connect("/api/v1/events") as ws:
            ws.send_json({"type": "ping"})
            ws.receive_json()
            assert len(service.events._queues) == 1
        client.get("/")
        assert len(service.events._queues) == 0


def test_ws_binary_frame_is_ignored(tmp_path: Path) -> None:
    (tmp_path / "stams.toml").write_text(SIM_DEVICE)
    service = parked_service(tmp_path)
    with (
        TestClient(
            create_app(service), base_url="http://localhost", headers={"host": "localhost"}
        ) as client,
        client.websocket_connect("/api/v1/events") as ws,
    ):
        ws.send_bytes(b"\x00")
        ws.send_json({"type": "ping"})
        assert ws.receive_json()["type"] == "pong"


def test_ws_send_failure_ends_stream_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "stams.toml").write_text(SIM_DEVICE)
    service = parked_service(tmp_path)

    send_attempted = threading.Event()

    async def failing_send_json(self: WebSocket, data: object, mode: str = "text") -> None:
        send_attempted.set()
        raise WebSocketDisconnect(1006)

    monkeypatch.setattr(WebSocket, "send_json", failing_send_json)
    with (
        caplog.at_level(logging.DEBUG, logger="stams"),
        TestClient(
            create_app(service), base_url="http://localhost", headers={"host": "localhost"}
        ) as client,
    ):
        with client.websocket_connect("/api/v1/events") as ws:
            ws.send_json({"type": "ping"})
            assert send_attempted.wait(timeout=5)
        assert len(service.events._queues) == 0
    noisy = [
        r for r in caplog.records if r.name.startswith("stams") and r.levelno >= logging.WARNING
    ]
    assert noisy == []


def test_ws_send_bug_is_logged_at_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "stams.toml").write_text(SIM_DEVICE)
    service = parked_service(tmp_path)

    send_attempted = threading.Event()

    async def broken_send_json(self: WebSocket, data: object, mode: str = "text") -> None:
        send_attempted.set()
        raise RuntimeError("boom")

    monkeypatch.setattr(WebSocket, "send_json", broken_send_json)
    with (
        caplog.at_level(logging.DEBUG, logger="stams"),
        TestClient(
            create_app(service), base_url="http://localhost", headers={"host": "localhost"}
        ) as client,
    ):
        with client.websocket_connect("/api/v1/events") as ws:
            ws.send_json({"type": "ping"})
            assert send_attempted.wait(timeout=5)
        assert len(service.events._queues) == 0
    warnings = [
        r for r in caplog.records if r.name.startswith("stams") and r.levelno == logging.WARNING
    ]
    assert len(warnings) == 1
    exc_info = warnings[0].exc_info
    assert isinstance(exc_info, tuple)
    assert "boom" in str(exc_info[1])


async def test_recent_keeps_the_last_events_oldest_first() -> None:
    hub = EventHub(recent=3)
    for i in range(5):
        hub.publish({"type": "device.health", "data": {"i": i}})
    assert [e["data"]["i"] for e in hub.recent()] == [2, 3, 4]


async def test_recent_skips_track_ticks() -> None:
    hub = EventHub()
    hub.publish({"type": "track.tick", "data": {}})
    hub.publish({"type": "track.state", "data": {}})
    assert [e["type"] for e in hub.recent()] == ["track.state"]


async def test_recent_skips_telemetry_frames() -> None:
    hub = EventHub()
    hub.publish({"type": "telemetry.frame", "data": {}})
    hub.publish({"type": "decoder.health", "data": {}})
    assert [e["type"] for e in hub.recent()] == ["decoder.health"]


async def test_recent_route_limits_and_orders(api: httpx.AsyncClient, service: Service) -> None:
    for i in range(3):
        service.events.publish({"type": "source.status", "data": {"i": i}})
    body = (await api.get("/events/recent", params={"limit": 2})).json()
    assert [e["data"]["i"] for e in body] == [1, 2]
    assert (await api.get("/events/recent", params={"limit": 0})).status_code == 422
