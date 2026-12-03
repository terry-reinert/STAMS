"""WebSocket stream of service events."""

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import Any

import anyio
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

_LOG = logging.getLogger("stams.api")

router = APIRouter()


async def _send_events(ws: WebSocket, queue: asyncio.Queue[dict[str, Any]]) -> None:
    """Forward queued events to the client until it disconnects."""
    try:
        while True:
            await ws.send_json(await queue.get())
    except WebSocketDisconnect:
        return


async def _answer_pings(
    ws: WebSocket, queue: asyncio.Queue[dict[str, Any]], scope: anyio.CancelScope
) -> None:
    """Read client messages until disconnect, replying to pings through ``queue``.

    Cancels ``scope`` when the receive side ends so the sender stops too.
    """
    try:
        while True:
            text = await ws.receive_text()
            if _is_ping(text):
                _queue_pong(queue)
    except WebSocketDisconnect:
        _LOG.debug("event client disconnected")
    finally:
        scope.cancel()


def _is_ping(text: str) -> bool:
    try:
        message = json.loads(text)
    except ValueError:
        return False
    return isinstance(message, dict) and message.get("type") == "ping"


def _queue_pong(queue: asyncio.Queue[dict[str, Any]]) -> None:
    try:
        queue.put_nowait({"type": "pong", "time": datetime.now(UTC).isoformat()})
    except asyncio.QueueFull:
        _LOG.warning("dropping pong for a client with a full queue")


@router.websocket("/events")
async def events(ws: WebSocket) -> None:
    """Stream ``{"type", "time", "data"}`` events; send ``{"type": "ping"}`` for a pong."""
    hub = ws.app.state.service.events
    await ws.accept()
    queue = hub.subscribe()
    try:
        async with anyio.create_task_group() as tg:
            tg.start_soon(_send_events, ws, queue)
            tg.start_soon(_answer_pings, ws, queue, tg.cancel_scope)
    finally:
        hub.unsubscribe(queue)
