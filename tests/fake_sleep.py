"""A tracker sleep that never waits on the real clock."""

import asyncio


class BoundedSleep:
    """Return at once for the first ``ticks`` calls, then wait until cancelled.

    Attributes:
        calls: How many times the sleep was awaited.
    """

    def __init__(self, ticks: int = 0) -> None:
        """Allow ``ticks`` sleeps to return before parking the caller."""
        self._ticks = ticks
        self.calls = 0

    async def __call__(self, seconds: float) -> None:
        """Yield to the event loop; past the allowance, wait until the task is cancelled."""
        self.calls += 1
        await asyncio.sleep(0)
        if self.calls > self._ticks:
            await asyncio.Event().wait()
