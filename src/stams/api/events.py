"""In-process fan-out of service events to subscribers."""

import asyncio
import logging
from collections import deque
from datetime import UTC, datetime
from typing import Any

_LOG = logging.getLogger("stams.api")

QUEUE_SIZE = 256
RECENT_SIZE = 500
TICK = "track.tick"
FRAME = "telemetry.frame"
LOSSY = frozenset({TICK, FRAME})


class EventHub:
    """Delivers each published event to every subscriber's queue.

    A subscriber whose queue is full misses events. A lossy event, ``track.tick`` or
    ``telemetry.frame``, arriving at a full queue is dropped. Any other event evicts the
    oldest queued lossy event to make room, so a stalled client still receives state
    changes and alerts. When the queue holds no lossy event, the arriving event is
    dropped.
    """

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
        is full loses a lossy event: the arriving one, or for any other event the
        oldest queued lossy one. A warning is logged at its first lost event, and the count it
        lost is logged once its queue has room again.

        Raises:
            ValueError: The event has no ``type``.
        """
        if "type" not in event:
            raise ValueError(f"event has no 'type': {event!r}")
        event = {"time": datetime.now(UTC).isoformat(), **event}
        if event["type"] not in LOSSY:
            self._recent.append(event)
        for queue in self._queues:
            self._deliver(queue, event)

    def recent(self) -> list[dict[str, Any]]:
        """Return the kept events, oldest first; lossy events are never kept."""
        return list(self._recent)

    def _deliver(self, queue: asyncio.Queue[dict[str, Any]], event: dict[str, Any]) -> None:
        dropped = self._dropped.get(queue, 0)
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            evicted = None if event["type"] in LOSSY else _evict_oldest_lossy(queue)
            if evicted is not None:
                queue.put_nowait(event)
                self._record_drop(queue, evicted)
            else:
                self._record_drop(queue, event["type"])
            return
        if dropped:
            del self._dropped[queue]
            _LOG.info("subscriber resumed delivery after dropping %d events", dropped)

    def _record_drop(self, queue: asyncio.Queue[dict[str, Any]], event_type: str) -> None:
        dropped = self._dropped.get(queue, 0)
        if not dropped:
            _LOG.warning(
                "dropping %r event for a subscriber with a full queue; further drops "
                "are counted until it drains",
                event_type,
            )
        self._dropped[queue] = dropped + 1


def _evict_oldest_lossy(queue: asyncio.Queue[dict[str, Any]]) -> str | None:
    """Remove the oldest lossy event from ``queue``, keeping the rest in order.

    Returns the evicted event's type, or None when the queue holds no lossy event.
    Synchronous on purpose: it must not yield, because draining and re-queuing is only
    safe while no subscriber ``get()`` can interleave.
    """
    queued = [queue.get_nowait() for _ in range(queue.qsize())]
    lossy = [i for i, event in enumerate(queued) if event["type"] in LOSSY]
    evicted = queued.pop(lossy[0])["type"] if lossy else None
    for event in queued:
        queue.put_nowait(event)
    return evicted
