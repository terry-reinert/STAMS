import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx

from stams.sources.base import PoliteFetcher, SourceHalted, SourceUnavailable

URL = "https://example.test/data.txt"
NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def make_fetcher(tmp_path: Path, client: httpx.AsyncClient) -> PoliteFetcher:
    return PoliteFetcher(tmp_path, client, "stams-test/1.0", now=lambda: NOW)


def write_cache(tmp_path: Path, body: str, age: timedelta) -> Path:
    path = tmp_path / "k.txt"
    path.write_text(body)
    stamp = (NOW - age).timestamp()
    os.utime(path, (stamp, stamp))
    return path


async def test_get_text_uses_cache_when_fresh(tmp_path: Path) -> None:
    write_cache(tmp_path, "cached", timedelta(minutes=5))
    async with httpx.AsyncClient() as client, respx.mock(assert_all_called=False) as router:
        route = router.get(URL).respond(200, text="new")
        text = await make_fetcher(tmp_path, client).get_text(
            URL, min_age=timedelta(hours=1), key="k"
        )
    assert text == "cached"
    assert route.call_count == 0


async def test_get_text_fetches_when_stale(tmp_path: Path) -> None:
    path = write_cache(tmp_path, "old", timedelta(hours=2))
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(URL).respond(200, text="new")
        fetcher = make_fetcher(tmp_path, client)
        text = await fetcher.get_text(URL, min_age=timedelta(hours=1), key="k")
        assert fetcher.cache_age("k") == timedelta(0)
    assert text == "new"
    assert path.read_text() == "new"
    assert list(tmp_path.iterdir()) == [path]


async def test_get_text_fetches_when_no_cache(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(URL).respond(200, text="fresh")
        fetcher = make_fetcher(tmp_path, client)
        assert fetcher.cache_age("k") is None
        text = await fetcher.get_text(URL, min_age=timedelta(hours=1), key="k")
    assert text == "fresh"


async def test_age_equal_to_min_age_is_stale(tmp_path: Path) -> None:
    write_cache(tmp_path, "old", timedelta(hours=1))
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(URL).respond(200, text="new")
        text = await make_fetcher(tmp_path, client).get_text(
            URL, min_age=timedelta(hours=1), key="k"
        )
    assert text == "new"


@pytest.mark.parametrize("status", [403, 404, 429, 500])
async def test_non_200_raises_source_halted_and_keeps_cache(tmp_path: Path, status: int) -> None:
    path = write_cache(tmp_path, "old", timedelta(hours=2))
    before = path.stat().st_mtime
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(URL).respond(status)
        with pytest.raises(SourceHalted) as info:
            await make_fetcher(tmp_path, client).get_text(URL, min_age=timedelta(hours=1), key="k")
    assert info.value.status_code == status
    assert str(info.value) == f"{URL} returned HTTP {status}"
    assert path.read_text() == "old"
    assert path.stat().st_mtime == before


@pytest.mark.parametrize(
    "error",
    [httpx.ConnectError("refused"), httpx.ReadTimeout("refused")],
    ids=["connect", "timeout"],
)
async def test_transport_error_raises_source_unavailable(
    tmp_path: Path, error: httpx.TransportError
) -> None:
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(URL).mock(side_effect=error)
        with pytest.raises(SourceUnavailable) as info:
            await make_fetcher(tmp_path, client).get_text(URL, min_age=timedelta(hours=1), key="k")
    assert not isinstance(info.value, SourceHalted)
    assert str(info.value) == f"{URL}: refused"


async def test_user_agent_and_gzip_headers_sent(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client, respx.mock() as router:
        route = router.get(URL).respond(200, text="x")
        await make_fetcher(tmp_path, client).get_text(URL, min_age=timedelta(hours=1), key="k")
    request = route.calls.last.request
    assert request.headers["User-Agent"] == "stams-test/1.0"
    assert "gzip" in request.headers["Accept-Encoding"]


async def test_non_ascii_body_round_trips_through_cache(tmp_path: Path) -> None:
    body = "OBJECT_NAME,Zarya-Écureuil-衛星\n"
    async with httpx.AsyncClient() as client, respx.mock() as router:
        route = router.get(URL).respond(200, content=body.encode("utf-8"))
        fetcher = make_fetcher(tmp_path, client)
        await fetcher.get_text(URL, min_age=timedelta(hours=1), key="k")
        again = await fetcher.get_text(URL, min_age=timedelta(hours=1), key="k")
    assert route.call_count == 1
    assert again == body
    assert (tmp_path / "k.txt").read_bytes() == body.encode("utf-8")


async def test_cache_file_vanishing_after_age_check_triggers_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write_cache(tmp_path, "old", timedelta(minutes=5))
    real_read_text = Path.read_text

    def vanishing_read_text(self: Path, *args: object, **kwargs: object) -> str:
        if self == path:
            path.unlink()
        return real_read_text(self, *args, **kwargs)  # ty: ignore[invalid-argument-type]

    monkeypatch.setattr(Path, "read_text", vanishing_read_text)
    async with httpx.AsyncClient() as client, respx.mock() as router:
        route = router.get(URL).respond(200, text="new")
        text = await make_fetcher(tmp_path, client).get_text(
            URL, min_age=timedelta(hours=1), key="k"
        )
    assert text == "new"
    assert route.call_count == 1


async def test_empty_body_is_not_cached(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(URL).respond(200, text="  \n")
        fetcher = make_fetcher(tmp_path, client)
        with pytest.raises(SourceUnavailable, match="empty body"):
            await fetcher.get_text(URL, min_age=timedelta(hours=1), key="k")
        assert fetcher.cache_age("k") is None


async def test_future_cache_mtime_is_stale(tmp_path: Path) -> None:
    write_cache(tmp_path, "future", timedelta(hours=-3))
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(URL).respond(200, text="new")
        text = await make_fetcher(tmp_path, client).get_text(
            URL, min_age=timedelta(hours=1), key="k"
        )
    assert text == "new"


async def test_discard_removes_cache_file(tmp_path: Path) -> None:
    path = write_cache(tmp_path, "body", timedelta(minutes=1))
    async with httpx.AsyncClient() as client:
        fetcher = make_fetcher(tmp_path, client)
        fetcher.discard("k")
        fetcher.discard("k")
    assert not path.exists()


async def test_cache_mtime_reads_the_file_time_without_the_clock(tmp_path: Path) -> None:
    write_cache(tmp_path, "old", timedelta(hours=5))
    async with httpx.AsyncClient() as client:
        fetcher = make_fetcher(tmp_path, client)
        assert fetcher.cache_mtime("k") == NOW - timedelta(hours=5)
        assert fetcher.cache_mtime("missing") is None


async def test_reuse_cache_returns_stale_body_and_renews_it(tmp_path: Path) -> None:
    write_cache(tmp_path, "old", timedelta(hours=5))
    async with httpx.AsyncClient() as client:
        fetcher = make_fetcher(tmp_path, client)
        checked = NOW - timedelta(minutes=30)
        assert fetcher.reuse_cache("k", verified_at=checked) == "old"
        assert fetcher.cache_age("k") == timedelta(minutes=30)
        assert fetcher.reuse_cache("missing", verified_at=checked) is None
