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


class ParkTickSleep:
    """Park the tracker's tick sleep and return at once for any longer wait.

    The service bounds its wait for a tick at two tick periods, so a track never ticks
    on its own while that wait still ends at once.
    """

    def __init__(self, tick_period: float = 1.0) -> None:
        """Park any sleep of at most ``tick_period`` seconds."""
        self._tick_period = tick_period

    async def __call__(self, seconds: float) -> None:
        """Wait until cancelled for a tick-period sleep; otherwise yield and return."""
        if seconds <= self._tick_period:
            await asyncio.Event().wait()
        await asyncio.sleep(0)
