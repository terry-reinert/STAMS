"""Tests for the refresh loop using fake sources and a real SQLite store."""

import asyncio
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import httpx
import pytest
import respx
from pydantic import BaseModel

from stams.catalog.models import ElementSet, ParseReport, SourceStatus, Transponder
from stams.catalog.store import CatalogStore
from stams.db import open_db
from stams.sources.base import PoliteFetcher, SourceHalted
from stams.sources.refresh import RefreshLoop
from tests.catalog.test_store import make_elements, make_transponder

T0 = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


class Empty(BaseModel):
    pass


class FakeElementSource:
    settings_model = Empty

    def __init__(self, name: str, interval: timedelta = timedelta(hours=2)) -> None:
        self.name = name
        self.interval = interval
        self.calls = 0
        self.error: Exception | None = None
        self.records: list[ElementSet] = [make_elements(source=name)]

    async def fetch(self, fetcher: PoliteFetcher) -> tuple[list[ElementSet], ParseReport]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.records, ParseReport(records=len(self.records), skipped=["bad line"])


class FakeTransponderSource:
    settings_model = Empty

    def __init__(self, name: str) -> None:
        self.name = name
        self.interval = timedelta(days=1)
        self.calls = 0
        self.records = [make_transponder().model_copy(update={"source": name})]

    async def fetch(self, fetcher: PoliteFetcher) -> tuple[list[Transponder], ParseReport]:
        self.calls += 1
        return self.records, ParseReport(records=len(self.records), skipped=[])


class HttpElementSource:
    settings_model = Empty
    url = "https://example.test/elements.txt"

    def __init__(self) -> None:
        self.name = "http"
        self.interval = timedelta(hours=2)
        self.calls = 0

    async def fetch(self, fetcher: PoliteFetcher) -> tuple[list[ElementSet], ParseReport]:
        self.calls += 1
        await fetcher.get_text(self.url, min_age=timedelta(0), key="http")
        return [make_elements(source=self.name)], ParseReport(records=1, skipped=[])


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[CatalogStore]:
    db = await open_db(tmp_path / "stams.db")
    try:
        yield CatalogStore(db)
    finally:
        await db.close()


@pytest.fixture
async def fetcher(tmp_path: Path) -> AsyncIterator[PoliteFetcher]:
    async with httpx.AsyncClient() as client:
        yield PoliteFetcher(tmp_path / "cache", client, "stams-test/1.0", now=lambda: T0)


def make_loop(sources: list, store: CatalogStore, fetcher: PoliteFetcher) -> RefreshLoop:  # type: ignore[type-arg]
    return RefreshLoop(sources, store, fetcher, now=lambda: T0)


async def status_of(store: CatalogStore, name: str):
    return next(s for s in await store.source_statuses() if s.name == name)


async def test_run_once_stores_records_and_status(
    store: CatalogStore, fetcher: PoliteFetcher
) -> None:
    elements = FakeElementSource("el")
    transponders = FakeTransponderSource("tr")
    await make_loop([elements, transponders], store, fetcher).run_once(T0)
    assert await store.latest_elements(25544) is not None
    assert len(await store.transponders_for(25544)) == 1
    status = await status_of(store, "el")
    assert (status.last_ok, status.last_attempt, status.halted) == (T0, T0, False)
    assert status.message == "1 records, 1 skipped"


async def test_refresh_skips_halted_source(store: CatalogStore, fetcher: PoliteFetcher) -> None:
    source = FakeElementSource("el")
    source.error = SourceHalted(429, "too many requests")
    loop = make_loop([source], store, fetcher)
    await loop.run_once(T0)
    status = await status_of(store, "el")
    assert status.halted
    assert status.message == "halted: too many requests"
    await loop.run_once(T0 + timedelta(days=1))
    assert source.calls == 1


async def test_halt_survives_restart(store: CatalogStore, fetcher: PoliteFetcher) -> None:
    source = FakeElementSource("el")
    source.error = SourceHalted(429, "slow down")
    await make_loop([source], store, fetcher).run_once(T0)
    await make_loop([source], store, fetcher).run_once(T0 + timedelta(days=1))
    assert source.calls == 1


async def test_refresh_respects_interval(store: CatalogStore, fetcher: PoliteFetcher) -> None:
    source = FakeElementSource("el", interval=timedelta(hours=2))
    loop = make_loop([source], store, fetcher)
    await loop.run_once(T0)
    await loop.run_once(T0 + timedelta(hours=1))
    assert source.calls == 1
    await loop.run_once(T0 + timedelta(hours=2))
    assert source.calls == 2


async def test_clear_halt_allows_next_run(store: CatalogStore, fetcher: PoliteFetcher) -> None:
    source = FakeElementSource("el")
    source.error = SourceHalted(403, "forbidden")
    loop = make_loop([source], store, fetcher)
    await loop.run_once(T0)
    source.error = None
    await loop.clear_halt("el")
    await loop.run_once(T0 + timedelta(minutes=1))
    assert source.calls == 2
    assert not (await status_of(store, "el")).halted


async def test_refresh_records_non_halt_error_and_retries_next_interval(
    store: CatalogStore, fetcher: PoliteFetcher
) -> None:
    source = FakeElementSource("el")
    source.error = ValueError("malformed body")
    loop = make_loop([source], store, fetcher)
    await loop.run_once(T0)
    status = await status_of(store, "el")
    assert (status.halted, status.last_error) == (False, "malformed body")
    assert status.message == "error: malformed body"
    source.error = None
    await loop.run_once(T0 + timedelta(hours=2))
    assert source.calls == 2
    assert (await status_of(store, "el")).last_error is None


async def test_connect_error_does_not_halt_and_retries_next_interval(
    store: CatalogStore, fetcher: PoliteFetcher
) -> None:
    source = HttpElementSource()
    loop = make_loop([source], store, fetcher)
    with respx.mock() as router:
        route = router.get(source.url)
        route.mock(side_effect=httpx.ConnectError("no route to host"))
        await loop.run_once(T0)
        status = await status_of(store, "http")
        assert status.halted is False
        assert status.last_error == f"{source.url}: no route to host"
        await loop.run_once(T0 + timedelta(hours=1))
        assert source.calls == 1
        route.mock(side_effect=None, return_value=httpx.Response(200, text="ok"))
        await loop.run_once(T0 + timedelta(hours=2))
    assert source.calls == 2
    recovered = await status_of(store, "http")
    assert (recovered.halted, recovered.last_error, recovered.last_ok) == (
        False,
        None,
        T0 + timedelta(hours=2),
    )


async def test_server_error_still_halts(store: CatalogStore, fetcher: PoliteFetcher) -> None:
    source = HttpElementSource()
    loop = make_loop([source], store, fetcher)
    with respx.mock() as router:
        router.get(source.url).respond(500)
        await loop.run_once(T0)
        await loop.run_once(T0 + timedelta(days=1))
    status = await status_of(store, "http")
    assert status.halted is True
    assert "HTTP 500" in status.message
    assert source.calls == 1


async def test_transponder_dropped_upstream_is_removed_on_next_run(
    store: CatalogStore, fetcher: PoliteFetcher
) -> None:
    other = FakeTransponderSource("other")
    source = FakeTransponderSource("tr")
    other.records = [make_transponder("o-1").model_copy(update={"source": "other"})]
    kept = make_transponder("t-kept").model_copy(update={"source": "tr"})
    dropped = make_transponder("t-dropped").model_copy(update={"source": "tr"})
    source.records = [kept, dropped]
    loop = make_loop([other, source], store, fetcher)
    await loop.run_once(T0)
    source.records = [kept]
    await loop.refresh_now("tr")
    assert sorted(t.uuid for t in await store.transponders_for(25544)) == ["o-1", "t-kept"]


async def test_empty_transponder_fetch_keeps_stored_rows(
    store: CatalogStore, fetcher: PoliteFetcher, caplog: pytest.LogCaptureFixture
) -> None:
    source = FakeTransponderSource("tr")
    loop = make_loop([source], store, fetcher)
    await loop.run_once(T0)
    source.records = []
    with caplog.at_level(logging.WARNING, logger="stams.sources"):
        await loop.run_once(T0 + timedelta(days=1))
    assert len(await store.transponders_for(25544)) == 1
    status = await status_of(store, "tr")
    assert (status.halted, status.last_error, status.last_ok) == (
        False,
        "fetch returned no records",
        T0,
    )
    assert "tr" in caplog.text and "no records" in caplog.text


async def test_empty_element_fetch_keeps_stored_rows(
    store: CatalogStore, fetcher: PoliteFetcher
) -> None:
    source = FakeElementSource("el")
    loop = make_loop([source], store, fetcher)
    await loop.run_once(T0)
    stored = await store.latest_elements(25544)
    source.records = []
    await loop.run_once(T0 + timedelta(hours=2))
    assert await store.latest_elements(25544) == stored
    status = await status_of(store, "el")
    assert (status.halted, status.last_error) == (False, "fetch returned no records; 1 skipped")
    source.records = [make_elements(source="el")]
    await loop.run_once(T0 + timedelta(hours=4))
    assert (await status_of(store, "el")).last_error is None


async def test_one_failing_source_does_not_stop_others(
    store: CatalogStore, fetcher: PoliteFetcher
) -> None:
    bad = FakeElementSource("bad")
    bad.error = RuntimeError("boom")
    good = FakeTransponderSource("good")
    await make_loop([bad, good], store, fetcher).run_once(T0)
    assert good.calls == 1


async def test_refresh_now_ignores_interval_but_not_halt(
    store: CatalogStore, fetcher: PoliteFetcher
) -> None:
    source = FakeElementSource("el")
    loop = make_loop([source], store, fetcher)
    await loop.run_once(T0)
    await loop.refresh_now("el")
    assert source.calls == 2
    source.error = SourceHalted(429, "stop")
    await loop.refresh_now("el")
    await loop.refresh_now("el")
    assert source.calls == 3


async def test_refresh_now_unknown_source_raises(
    store: CatalogStore, fetcher: PoliteFetcher
) -> None:
    with pytest.raises(KeyError, match="nope"):
        await make_loop([], store, fetcher).refresh_now("nope")


class ContendedLock(asyncio.Lock):
    """A lock that signals when a task starts waiting for it while it is held."""

    def __init__(self) -> None:
        super().__init__()
        self.contended = asyncio.Event()

    async def acquire(self) -> Literal[True]:
        if self.locked():
            self.contended.set()
        return await super().acquire()


def watch_lock(loop: RefreshLoop, name: str) -> ContendedLock:
    lock = ContendedLock()
    loop._locks[name] = lock
    return lock


class BlockingSource(FakeElementSource):
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.entered = asyncio.Event()
        self.gate = asyncio.Event()
        self.in_flight = 0
        self.max_in_flight = 0

    async def fetch(self, fetcher: PoliteFetcher) -> tuple[list[ElementSet], ParseReport]:
        self.entered.set()
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await self.gate.wait()
            return await super().fetch(fetcher)
        finally:
            self.in_flight -= 1


async def test_concurrent_refreshes_of_one_source_are_serialised(
    store: CatalogStore, fetcher: PoliteFetcher
) -> None:
    source = BlockingSource("a")
    loop = make_loop([source], store, fetcher)
    lock = watch_lock(loop, "a")
    first = asyncio.create_task(loop.refresh_now("a"))
    await source.entered.wait()
    second = asyncio.create_task(loop.refresh_now("a"))
    async with asyncio.timeout(5):
        await lock.contended.wait()
    source.gate.set()
    await asyncio.gather(first, second)
    assert source.calls == 2
    assert source.max_in_flight == 1


async def test_clear_halt_waits_for_running_fetch_and_is_not_clobbered(
    store: CatalogStore, fetcher: PoliteFetcher
) -> None:
    source = BlockingSource("a")
    source.error = SourceHalted(429, "stop")
    loop = make_loop([source], store, fetcher)
    lock = watch_lock(loop, "a")
    running = asyncio.create_task(loop.refresh_now("a"))
    await source.entered.wait()
    clearing = asyncio.create_task(loop.clear_halt("a"))
    async with asyncio.timeout(5):
        await lock.contended.wait()
    source.gate.set()
    await asyncio.gather(running, clearing)
    assert not (await status_of(store, "a")).halted


async def test_store_failure_for_one_source_does_not_stop_others(
    store: CatalogStore,
    fetcher: PoliteFetcher,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    broken = FakeElementSource("a")
    healthy = FakeTransponderSource("b")
    real_upsert = store.upsert_elements

    async def failing_upsert(records: list[ElementSet], *, source: str) -> int:
        if source == "a":
            raise RuntimeError("disk full")
        return await real_upsert(records, source=source)

    monkeypatch.setattr(store, "upsert_elements", failing_upsert)
    with caplog.at_level(logging.ERROR, logger="stams.sources"):
        await make_loop([broken, healthy], store, fetcher).run_once(T0)
    assert healthy.calls == 1
    assert len(await store.transponders_for(25544)) == 1
    assert "a" in caplog.text
    assert (await status_of(store, "a")).last_error == "disk full"


async def test_on_status_reports_each_save_with_stored_count(
    store: CatalogStore, fetcher: PoliteFetcher
) -> None:
    seen: list[tuple[str, str, int]] = []
    sources: list[Any] = [FakeElementSource("el")]
    loop = RefreshLoop(
        sources,
        store,
        fetcher,
        now=lambda: T0,
        on_status=lambda status, stored: seen.append((status.name, status.message, stored)),
    )
    await loop.run_once(T0)
    assert seen[0][2] == 0
    assert seen[-1] == ("el", "1 records, 1 skipped", 1)


async def test_failing_on_status_callback_does_not_stop_refresh(
    store: CatalogStore, fetcher: PoliteFetcher
) -> None:
    def boom(status: SourceStatus, stored: int) -> None:
        raise RuntimeError("listener broke")

    sources: list[Any] = [FakeElementSource("el")]
    loop = RefreshLoop(sources, store, fetcher, now=lambda: T0, on_status=boom)
    await loop.run_once(T0)
    assert (await status_of(store, "el")).last_ok == T0


async def test_clear_halt_unknown_source_raises(
    store: CatalogStore, fetcher: PoliteFetcher
) -> None:
    with pytest.raises(KeyError):
        await make_loop([], store, fetcher).clear_halt("nope")
    assert await store.source_statuses() == []


async def test_concurrent_first_refreshes_share_one_status_cache(
    store: CatalogStore, fetcher: PoliteFetcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = 0
    original = store.source_statuses

    async def slow_statuses() -> list[SourceStatus]:
        nonlocal reads
        reads += 1
        await asyncio.sleep(0.01)
        return await original()

    monkeypatch.setattr(store, "source_statuses", slow_statuses)
    loop = make_loop([FakeElementSource("a"), FakeElementSource("b")], store, fetcher)
    await asyncio.gather(loop.refresh_now("a"), loop.refresh_now("b"))
    assert reads == 1
    assert (await status_of(store, "a")).last_ok is not None
    assert (await status_of(store, "b")).last_ok is not None


async def test_failed_status_write_leaves_cache_unchanged(
    store: CatalogStore, fetcher: PoliteFetcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_save = store.set_source_status
    writes = 0

    async def fail_second_write(status: SourceStatus) -> None:
        nonlocal writes
        writes += 1
        if writes == 2:
            raise RuntimeError("disk full")
        await real_save(status)

    monkeypatch.setattr(store, "set_source_status", fail_second_write)
    loop = make_loop([FakeElementSource("a")], store, fetcher)
    await loop.refresh_now("a")
    assert writes == 2
    cached = await loop._status("a")
    assert cached.last_attempt == T0
    assert cached.last_ok is None
    assert cached == (await status_of(store, "a")).model_copy(update={"interval_s": 7200})


async def test_empty_fetch_message_includes_skipped_count(
    store: CatalogStore, fetcher: PoliteFetcher
) -> None:
    source = FakeElementSource("a")
    source.records = []
    loop = make_loop([source], store, fetcher)
    await loop.refresh_now("a")
    assert (await status_of(store, "a")).message == "empty: fetch returned no records; 1 skipped"


async def test_status_carries_the_source_interval_in_seconds(
    store: CatalogStore, fetcher: PoliteFetcher
) -> None:
    seen: list[SourceStatus] = []
    source = FakeElementSource("el", interval=timedelta(hours=2))
    loop = RefreshLoop(
        [source],  # ty: ignore[invalid-argument-type]  # fake source
        store,
        fetcher,
        now=lambda: T0,
        on_status=lambda status, _: seen.append(status),
    )
    await loop.run_once(T0)
    assert {status.interval_s for status in seen} == {7200}
    assert [(s.name, s.interval_s) for s in await loop.statuses()] == [("el", 7200)]


async def test_statuses_include_a_configured_source_that_never_ran(
    store: CatalogStore, fetcher: PoliteFetcher
) -> None:
    loop = make_loop([FakeElementSource("el", interval=timedelta(hours=3))], store, fetcher)
    [status] = await loop.statuses()
    assert (status.name, status.interval_s, status.last_attempt) == ("el", 10800, None)


async def test_statuses_report_no_interval_for_a_source_no_longer_configured(
    store: CatalogStore, fetcher: PoliteFetcher
) -> None:
    await make_loop([FakeElementSource("old")], store, fetcher).run_once(T0)
    assert [(s.name, s.interval_s) for s in await make_loop([], store, fetcher).statuses()] == [
        ("old", None)
    ]


class CancelDroppingSource(FakeElementSource):
    """Replaces the cancellation of its fetch with an error, as a task group can."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.entered = asyncio.Event()

    async def fetch(self, fetcher: PoliteFetcher) -> tuple[list[ElementSet], ParseReport]:
        self.entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise ExceptionGroup("connect failed", [RuntimeError("refused")]) from None
        raise AssertionError("unreachable")


async def test_run_forever_stops_when_a_fetch_swallows_its_cancellation(
    store: CatalogStore, fetcher: PoliteFetcher
) -> None:
    dropper, later = CancelDroppingSource("dropper"), FakeElementSource("later")
    task = asyncio.create_task(make_loop([dropper, later], store, fetcher).run_forever())
    try:
        await dropper.entered.wait()
        task.cancel()
        await asyncio.wait({task}, timeout=5)
        assert task.cancelled()
        assert later.calls == 0
    finally:
        task.cancel()
        await asyncio.wait({task}, timeout=1)
