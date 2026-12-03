"""Tests for the event hub."""

import logging
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from stams.api.app import create_app
from stams.api.events import QUEUE_SIZE, EventHub
from stams.service import Service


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


def test_websocket_streams_events_and_answers_ping(tmp_path: Path) -> None:
    (tmp_path / "stams.toml").write_text(SIM_DEVICE)
    service = Service(tmp_path)
    with TestClient(create_app(service)) as client:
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
    service = Service(tmp_path)
    with TestClient(create_app(service)) as client:
        with client.websocket_connect("/api/v1/events") as ws:
            ws.send_json({"type": "ping"})
            ws.receive_json()
            assert len(service.events._queues) == 1
        client.get("/")
        assert len(service.events._queues) == 0
