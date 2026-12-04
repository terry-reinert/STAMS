"""A service whose scheduler loop never ticks on its own in tests."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx

from stams.service import Service
from tests.fake_sleep import ParkTickSleep


def parked_service(
    data_dir: Path,
    *,
    settings_path: Path | None = None,
    http_client: httpx.AsyncClient | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    tracker_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> Service:
    """Build a service whose scheduler sleep parks, so tests call ``tick`` themselves.

    A free-running scheduler predicts passes in a thread and publishes
    ``schedule.updated`` on its first tick, which would interleave with event
    assertions in tests that do not exercise the scheduler.

    Args:
        data_dir: Data directory handed to the service.
        settings_path: Settings file; defaults to ``stams.toml`` inside ``data_dir``.
        http_client: Client shared by sources; the service builds one when omitted.
        now: Clock returning the current UTC time.
        tracker_sleep: Awaitable sleep the tracker waits on between ticks.
    """
    return Service(
        data_dir,
        settings_path=settings_path,
        http_client=http_client,
        now=now,
        tracker_sleep=tracker_sleep,
        scheduler_sleep=ParkTickSleep(),
    )
