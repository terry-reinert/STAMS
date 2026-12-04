"""WebSocket stream of service events."""

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import Annotated, Any

import anyio
from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from stams.api.deps import ServiceDep
from stams.api.events import RECENT_SIZE

_LOG = logging.getLogger("stams.api")

router = APIRouter()


async def _send_events(
    ws: WebSocket, queue: asyncio.Queue[dict[str, Any]], scope: anyio.CancelScope
) -> None:
    """Forward queued events to the client until a send fails.

    Cancels ``scope`` on any send failure so the receive side ends too. A client
    disconnect is logged at debug level; any other failure is logged as a warning.
    """
    try:
        while True:
            await ws.send_json(await queue.get())
    except WebSocketDisconnect:
        _LOG.debug("event client disconnected during send")
        scope.cancel()
    except Exception:
        _LOG.warning("event send failed; closing stream", exc_info=True)
        scope.cancel()


async def _answer_pings(
    ws: WebSocket, queue: asyncio.Queue[dict[str, Any]], scope: anyio.CancelScope
) -> None:
    """Read client messages until disconnect, replying to pings through ``queue``.

    Binary frames and malformed messages are ignored. Cancels ``scope`` when the
    receive side ends so the sender stops too.
    """
    try:
        while True:
            message = await ws.receive()
            if message["type"] == "websocket.disconnect":
                _LOG.debug("event client disconnected")
                return
            text = message.get("text")
            if text is not None and _is_ping(text):
                _queue_pong(queue)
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


@router.get("/events/recent")
async def recent_events(
    service: ServiceDep, limit: Annotated[int, Query(ge=1, le=RECENT_SIZE)] = 200
) -> list[dict[str, Any]]:
    """Return the newest ``limit`` kept events, oldest first; ``track.tick`` is never kept."""
    return service.events.recent()[-limit:]


@router.websocket("/events")
async def events(ws: WebSocket) -> None:
    """Stream ``{"type", "time", "data"}`` events; send ``{"type": "ping"}`` for a pong.

    A client that stops reading loses ``track.tick`` events first, so ``track.state`` and
    ``track.alert`` still arrive until its queue holds nothing but other events.
    """
    hub = ws.app.state.service.events
    await ws.accept()
    queue = hub.subscribe()
    try:
        async with anyio.create_task_group() as tg:
            tg.start_soon(_send_events, ws, queue, tg.cancel_scope)
            tg.start_soon(_answer_pings, ws, queue, tg.cancel_scope)
    finally:
        hub.unsubscribe(queue)
