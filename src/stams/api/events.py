"""In-process fan-out of service events to subscribers."""

import asyncio
import logging
from collections import deque
from datetime import UTC, datetime
from typing import Any

_LOG = logging.getLogger("stams.api")

QUEUE_SIZE = 256
RECENT_SIZE = 500
UNLOGGED = frozenset({"track.tick"})


class EventHub:
    """Delivers each published event to every subscriber's queue."""

    def __init__(self, *, recent: int = RECENT_SIZE) -> None:
        """Create a hub with no subscribers.

        Args:
            recent: How many of the latest events to keep for late joiners.
        """
        self._recent: deque[dict[str, Any]] = deque(maxlen=recent)
        self._queues: set[asyncio.Queue[dict[str, Any]]] = set()
        self._dropped: dict[asyncio.Queue[dict[str, Any]], int] = {}

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        """Register and return a new subscriber queue holding up to 256 events."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=QUEUE_SIZE)
        self._queues.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        """Stop delivering to ``queue``; unknown queues are ignored."""
        self._queues.discard(queue)
        self._dropped.pop(queue, None)

    def publish(self, event: dict[str, Any]) -> None:
        """Put a timestamped copy of ``event`` on every subscriber queue.

        A ``time`` key (UTC ISO 8601) is added when missing. A subscriber whose queue
        is full misses the event. A warning is logged at its first missed event, and
        the count it missed is logged once its queue has room again.

        Raises:
            ValueError: The event has no ``type``.
        """
        if "type" not in event:
            raise ValueError(f"event has no 'type': {event!r}")
        event = {"time": datetime.now(UTC).isoformat(), **event}
        if event["type"] not in UNLOGGED:
            self._recent.append(event)
        for queue in self._queues:
            self._deliver(queue, event)

    def recent(self) -> list[dict[str, Any]]:
        """Return the kept events, oldest first; ``track.tick`` events are never kept."""
        return list(self._recent)

    def _deliver(self, queue: asyncio.Queue[dict[str, Any]], event: dict[str, Any]) -> None:
        dropped = self._dropped.get(queue, 0)
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            if not dropped:
                _LOG.warning(
                    "dropping %r event for a subscriber with a full queue; further drops "
                    "are counted until it drains",
                    event["type"],
                )
            self._dropped[queue] = dropped + 1
            return
        if dropped:
            del self._dropped[queue]
            _LOG.info("subscriber resumed delivery after dropping %d events", dropped)
