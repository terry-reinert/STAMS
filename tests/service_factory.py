"""A service whose scheduler loop never ticks on its own in tests."""

from pathlib import Path
from typing import Any

from stams.service import Service
from tests.fake_sleep import ParkTickSleep


def parked_service(data_dir: Path, **kwargs: Any) -> Service:
    """Build a service whose scheduler sleep parks, so tests call ``tick`` themselves.

    A free-running scheduler predicts passes in a thread and publishes
    ``schedule.updated`` on its first tick, which would interleave with event
    assertions in tests that do not exercise the scheduler.

    Args:
        data_dir: Data directory handed to the service.
        **kwargs: Any other ``Service`` keyword arguments.
    """
    return Service(data_dir, scheduler_sleep=ParkTickSleep(), **kwargs)
