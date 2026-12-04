"""Scheduled refresh of element and transponder sources."""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from stams.catalog.models import ElementSet, SourceStatus, Transponder
from stams.catalog.store import CatalogStore
from stams.sources.base import (
    ElementSource,
    PoliteFetcher,
    SourceHalted,
    SourceUnavailable,
    TransponderSource,
)

_LOG = logging.getLogger("stams.sources")


EMPTY_FETCH = "fetch returned no records"


class EmptyFetch(Exception):  # noqa: N818 - names the condition, like SourceHalted
    """A fetch succeeded but produced no records, so nothing stored is replaced."""


def _blank_status(name: str) -> SourceStatus:
    return SourceStatus(
        name=name, last_ok=None, last_attempt=None, last_error=None, halted=False, message=""
    )


def _raise_if_cancelling() -> None:
    """Raise ``CancelledError`` if the current task has a cancellation still pending."""
    task = asyncio.current_task()
    if task is not None and task.cancelling():
        raise asyncio.CancelledError


class RefreshLoop:
    """Runs each source on its interval and records the outcome in the store."""

    def __init__(
        self,
        sources: list[ElementSource | TransponderSource],
        store: CatalogStore,
        fetcher: PoliteFetcher,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        on_status: Callable[[SourceStatus, int], None] | None = None,
    ) -> None:
        """Create a loop.

        Args:
            sources: Sources to run.
            store: Where records and statuses are written.
            fetcher: Polite fetcher handed to every source.
            now: Clock returning the current UTC time.
            on_status: Called as ``(status, records_stored)`` after each status is saved;
                the count is zero except after a successful fetch.
        """
        self._on_status = on_status
        self._sources = sources
        self._store = store
        self._fetcher = fetcher
        self._now = now
        self._statuses: dict[str, SourceStatus] | None = None
        self._locks: dict[str, asyncio.Lock] = {}
        self._load_lock = asyncio.Lock()

    async def _load(self) -> dict[str, SourceStatus]:
        async with self._load_lock:
            if self._statuses is None:
                self._statuses = {s.name: s for s in await self._store.source_statuses()}
            return self._statuses

    async def _status(self, name: str) -> SourceStatus:
        statuses = await self._load()
        return statuses.get(name, _blank_status(name))

    def _with_interval(self, status: SourceStatus) -> SourceStatus:
        source = next((s for s in self._sources if s.name == status.name), None)
        seconds = None if source is None else int(source.interval.total_seconds())
        return status.model_copy(update={"interval_s": seconds})

    async def statuses(self) -> list[SourceStatus]:
        """Return a status for every recorded or configured source, ordered by name.

        A configured source that has never run gets a blank status. Each status carries
        its source's interval, or None when no configured source has the name.
        """
        by_name = {status.name: status for status in await self._store.source_statuses()}
        for source in self._sources:
            by_name.setdefault(source.name, _blank_status(source.name))
        return [self._with_interval(by_name[name]) for name in sorted(by_name)]

    async def _save(self, status: SourceStatus, stored: int = 0) -> None:
        status = self._with_interval(status)
        statuses = await self._load()
        await self._store.set_source_status(status)
        statuses[status.name] = status
        if self._on_status is None:
            return
        try:
            self._on_status(status, stored)
        except Exception:
            _LOG.exception("status callback failed for source %s", status.name)

    def _due(
        self, source: ElementSource | TransponderSource, status: SourceStatus, now: datetime
    ) -> bool:
        if status.halted:
            return False
        return status.last_attempt is None or now - status.last_attempt >= source.interval

    async def _fetch_and_store(self, source: ElementSource | TransponderSource) -> tuple[int, int]:
        records, report = await source.fetch(self._fetcher)
        if not records:
            detail = f"; {len(report.skipped)} skipped" if report.skipped else ""
            raise EmptyFetch(f"{EMPTY_FETCH}{detail}")
        elements = [r for r in records if isinstance(r, ElementSet)]
        transponders = [r for r in records if isinstance(r, Transponder)]
        await self._store.upsert_elements(elements, source=source.name)
        await self._store.upsert_transponders(transponders, source=source.name)
        return len(records), len(report.skipped)

    def _lock(self, name: str) -> asyncio.Lock:
        return self._locks.setdefault(name, asyncio.Lock())

    async def _run_source(self, source: ElementSource | TransponderSource, now: datetime) -> None:
        attempted = (await self._status(source.name)).model_copy(update={"last_attempt": now})
        await self._save(attempted)
        stored = 0
        try:
            stored, skipped = await self._fetch_and_store(source)
        except SourceHalted as exc:
            update = {"halted": True, "last_error": str(exc), "message": f"halted: {exc}"}
        except (SourceUnavailable, EmptyFetch) as exc:
            _LOG.warning("source %s: %s; retrying next interval", source.name, exc)
            kind = "unavailable" if isinstance(exc, SourceUnavailable) else "empty"
            update = {"halted": False, "last_error": str(exc), "message": f"{kind}: {exc}"}
        except Exception as exc:
            _LOG.exception("source %s failed", source.name)
            update = {"halted": False, "last_error": str(exc), "message": f"error: {exc}"}
        else:
            update = {
                "last_ok": now,
                "last_error": None,
                "halted": False,
                "message": f"{stored} records, {skipped} skipped",
            }
        await self._save((await self._status(source.name)).model_copy(update=update), stored)

    async def _run_isolated(
        self, source: ElementSource | TransponderSource, now: datetime, *, only_if_due: bool
    ) -> None:
        """Run one source under its lock; log and swallow any failure.

        Raises:
            asyncio.CancelledError: The task was cancelled during the run, including when
                the fetch replaced the cancellation with an error, as a task group that
                fails while it is cancelled does.
        """
        try:
            async with self._lock(source.name):
                status = await self._status(source.name)
                if status.halted or (only_if_due and not self._due(source, status, now)):
                    return
                await self._run_source(source, now)
        except Exception:
            _LOG.exception("refresh of source %s failed", source.name)
        _raise_if_cancelling()

    async def run_once(self, now: datetime) -> None:
        """Run every source that is not halted and whose interval has elapsed."""
        for source in self._sources:
            await self._run_isolated(source, now, only_if_due=True)

    def _source(self, name: str) -> ElementSource | TransponderSource:
        source = next((s for s in self._sources if s.name == name), None)
        if source is None:
            raise KeyError(f"unknown source {name!r}")
        return source

    async def refresh_now(self, name: str) -> None:
        """Run one source immediately, ignoring its interval but not a halt.

        Raises:
            KeyError: If no source has that name.
        """
        source = self._source(name)
        await self._run_isolated(source, self._now(), only_if_due=False)

    async def clear_halt(self, name: str) -> None:
        """Clear a source's halt so the next ``run_once`` tries it immediately.

        Raises:
            KeyError: If no source has that name.
        """
        self._source(name)
        async with self._lock(name):
            status = await self._status(name)
            await self._save(status.model_copy(update={"halted": False, "last_attempt": None}))

    async def run_forever(self, period: timedelta = timedelta(minutes=5)) -> None:
        """Run due sources every ``period`` until cancelled."""
        while True:
            try:
                await self.run_once(self._now())
            except Exception:
                _LOG.exception("refresh pass failed")
            await asyncio.sleep(period.total_seconds())
