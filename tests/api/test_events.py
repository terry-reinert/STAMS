"""Tests for the event hub."""

import logging

import pytest

from stams.api.events import QUEUE_SIZE, EventHub


async def test_publish_reaches_every_subscriber() -> None:
    hub = EventHub()
    first, second = hub.subscribe(), hub.subscribe()
    hub.publish({"type": "x", "data": {}})
    assert first.get_nowait() == {"type": "x", "data": {}}
    assert second.get_nowait() == {"type": "x", "data": {}}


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
