"""In-process fan-out of service events to subscribers."""

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

_LOG = logging.getLogger("stams.api")

QUEUE_SIZE = 256


class EventHub:
    """Delivers each published event to every subscriber's queue."""

    def __init__(self) -> None:
        """Create a hub with no subscribers."""
        self._queues: set[asyncio.Queue[dict[str, Any]]] = set()

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        """Register and return a new subscriber queue holding up to 256 events."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=QUEUE_SIZE)
        self._queues.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        """Stop delivering to ``queue``; unknown queues are ignored."""
        self._queues.discard(queue)

    def publish(self, event: dict[str, Any]) -> None:
        """Put a timestamped copy of ``event`` on every subscriber queue.

        A ``time`` key (UTC ISO 8601) is added when missing. A subscriber whose queue
        is full misses the event and a warning is logged.

        Raises:
            ValueError: The event has no ``type``.
        """
        if "type" not in event:
            raise ValueError(f"event has no 'type': {event!r}")
        event = {"time": datetime.now(UTC).isoformat(), **event}
        for queue in self._queues:
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                _LOG.warning(
                    "dropping %r event for a subscriber with a full queue", event.get("type")
                )
