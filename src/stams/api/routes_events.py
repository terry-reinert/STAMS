"""WebSocket stream of service events."""

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

_LOG = logging.getLogger("stams.api")

router = APIRouter()


async def _send_events(ws: WebSocket, queue: asyncio.Queue[dict[str, Any]]) -> None:
    while True:
        await ws.send_json(await queue.get())


async def _answer_pings(ws: WebSocket, queue: asyncio.Queue[dict[str, Any]]) -> None:
    """Read client messages until disconnect; reply to pings through ``queue``."""
    while True:
        try:
            text = await ws.receive_text()
        except WebSocketDisconnect:
            return
        try:
            message = json.loads(text)
        except ValueError:
            continue
        if isinstance(message, dict) and message.get("type") == "ping":
            pong = {"type": "pong", "time": datetime.now(UTC).isoformat()}
            try:
                queue.put_nowait(pong)
            except asyncio.QueueFull:
                _LOG.warning("dropping pong for a client with a full queue")


@router.websocket("/events")
async def events(ws: WebSocket) -> None:
    """Stream ``{"type", "time", "data"}`` events; send ``{"type": "ping"}`` for a pong."""
    hub = ws.app.state.service.events
    await ws.accept()
    queue = hub.subscribe()
    tasks = [
        asyncio.create_task(_send_events(ws, queue)),
        asyncio.create_task(_answer_pings(ws, queue)),
    ]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        hub.unsubscribe(queue)
        for task in tasks:
            task.cancel()
    for task in done:
        if not task.cancelled() and task.exception() is not None:
            _LOG.warning("event stream ended with %r", task.exception())
