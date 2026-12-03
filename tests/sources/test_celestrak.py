import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx
from pydantic import ValidationError

from stams.sources.base import PoliteFetcher, SourceHalted
from stams.sources.celestrak import CelestrakSettings, CelestrakSource
from stams.sources.registry import ELEMENT_SOURCES, load_plugins

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
CSV = (Path(__file__).parent.parent / "fixtures" / "celestrak_amateur_sample.csv").read_text()
BASE = "https://celestrak.org/NORAD/elements/gp.php"


def make_source(*groups: str) -> CelestrakSource:
    return CelestrakSource(CelestrakSettings(groups=list(groups)), now=lambda: NOW)


def make_fetcher(tmp_path: Path, client: httpx.AsyncClient) -> PoliteFetcher:
    return PoliteFetcher(tmp_path, client, "stams-test/1.0", now=lambda: NOW)


async def test_fetches_each_group_with_csv_format(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client, respx.mock() as router:
        amateur = router.get(BASE, params={"GROUP": "amateur", "FORMAT": "CSV"}).respond(
            200, text=CSV
        )
        stations = router.get(BASE, params={"GROUP": "stations", "FORMAT": "CSV"}).respond(
            200, text=CSV
        )
        records, report = await make_source("amateur", "stations").fetch(
            make_fetcher(tmp_path, client)
        )
    assert amateur.call_count == 1
    assert stations.call_count == 1
    assert len(records) == report.records
    assert report.records > 0
    assert report.records % 2 == 0


async def test_second_call_within_two_hours_hits_cache(tmp_path: Path) -> None:
    source = make_source("amateur")
    async with httpx.AsyncClient() as client, respx.mock() as router:
        route = router.get(BASE).respond(200, text=CSV)
        fetcher = make_fetcher(tmp_path, client)
        first, _ = await source.fetch(fetcher)
        second, _ = await source.fetch(fetcher)
    assert route.call_count == 1
    assert len(second) == len(first)


async def test_cache_older_than_two_hours_refetches(tmp_path: Path) -> None:
    source = make_source("amateur")
    later = NOW + timedelta(hours=2)
    async with httpx.AsyncClient() as client, respx.mock() as router:
        route = router.get(BASE).respond(200, text=CSV)
        router.get(INDEX).respond(200, json=index_body(later))
        await source.fetch(make_fetcher(tmp_path, client))
        stale = PoliteFetcher(tmp_path, client, "stams-test/1.0", now=lambda: later)
        await source.fetch(stale)
    assert route.call_count == 2


async def test_403_halts_source_and_no_further_groups_requested(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client, respx.mock(assert_all_called=False) as router:
        first = router.get(BASE, params={"GROUP": "amateur"}).respond(403)
        second = router.get(BASE, params={"GROUP": "stations"}).respond(200, text=CSV)
        with pytest.raises(SourceHalted) as raised:
            await make_source("amateur", "stations").fetch(make_fetcher(tmp_path, client))
    assert raised.value.status_code == 403
    assert first.call_count == 1
    assert second.call_count == 0


async def test_records_tagged_with_source_name_and_fetch_time(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(BASE).respond(200, text=CSV)
        records, _ = await make_source("amateur").fetch(make_fetcher(tmp_path, client))
    assert records
    assert {r.source for r in records} == {"celestrak"}
    assert {r.fetched_at for r in records} == {NOW}


async def test_skipped_lines_are_prefixed_with_group(tmp_path: Path) -> None:
    header, first_row, *_ = CSV.splitlines()
    bad = f"{header}\n{first_row}\nnot,a,valid,row\n"
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(BASE).respond(200, text=bad)
        records, report = await make_source("cubesat").fetch(make_fetcher(tmp_path, client))
    assert report.records == len(records) == 1
    assert len(report.skipped) == 1
    assert report.skipped[0].startswith("cubesat: ")


def test_defaults_and_interval() -> None:
    source = CelestrakSource(CelestrakSettings())
    assert source.name == "celestrak"
    assert source.interval == timedelta(hours=2)
    assert CelestrakSettings().groups == ["amateur", "cubesat", "satnogs", "stations"]
    assert CelestrakSource.settings_model is CelestrakSettings


def test_entry_point_registered() -> None:
    assert load_plugins(ELEMENT_SOURCES)["celestrak"] is CelestrakSource


@pytest.mark.parametrize("name", ["a/b", "../x", "a b", "", "a?b=1"])
def test_group_name_is_validated(name: str) -> None:
    with pytest.raises(ValidationError):
        CelestrakSettings(groups=[name])


def test_group_name_accepts_letters_digits_dash_underscore() -> None:
    assert CelestrakSettings(groups=["Cube-Sat_2"]).groups == ["Cube-Sat_2"]


INDEX = "https://celestrak.org/NORAD/elements/jsonDir.php"


def index_body(lastmod: datetime, name: str = "gp-data.csv") -> list[dict[str, object]]:
    return [
        {"FILE_NAME": "other.csv", "FILE_SIZE": 1, "FILE_MTIME": "2001-01-01 00:00:00 UTC"},
        {
            "FILE_NAME": name,
            "FILE_SIZE": 12345,
            "FILE_MTIME": lastmod.strftime("%Y-%m-%d %H:%M:%S UTC"),
        },
    ]


def later_source() -> CelestrakSource:
    return CelestrakSource(
        CelestrakSettings(groups=["amateur"]), now=lambda: NOW + timedelta(hours=3)
    )


async def stale_setup(tmp_path: Path, client: httpx.AsyncClient) -> PoliteFetcher:
    source = make_source("amateur")
    with respx.mock() as router:
        router.get(BASE).respond(200, text=CSV)
        await source.fetch(make_fetcher(tmp_path, client))
    return PoliteFetcher(tmp_path, client, "stams-test/1.0", now=lambda: NOW + timedelta(hours=3))


async def test_unchanged_index_skips_group_download(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client:
        later = await stale_setup(tmp_path, client)
        with respx.mock(assert_all_called=False) as router:
            group = router.get(BASE).respond(200, text=CSV)
            index = router.get(INDEX).respond(200, json=index_body(NOW - timedelta(minutes=5)))
            records, _ = await later_source().fetch(later)
            assert later.cache_age("celestrak-amateur") == timedelta(0)
    assert index.call_count == 1
    assert group.call_count == 0
    assert records


async def test_newer_index_entry_refetches_group(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client:
        later = await stale_setup(tmp_path, client)
        with respx.mock() as router:
            group = router.get(BASE).respond(200, text=CSV)
            router.get(INDEX).respond(200, json=index_body(NOW + timedelta(hours=1)))
            await later_source().fetch(later)
    assert group.call_count == 1


@pytest.mark.parametrize(
    "failure", ["bad json", "wrong shape", "no master", "bad time", "unavailable"]
)
async def test_index_failure_falls_through_to_group_download(
    tmp_path: Path, failure: str, caplog: pytest.LogCaptureFixture
) -> None:
    async with httpx.AsyncClient() as client:
        later = await stale_setup(tmp_path, client)
        with respx.mock() as router:
            group = router.get(BASE).respond(200, text=CSV)
            index = router.get(INDEX)
            if failure == "bad json":
                index.respond(200, text="<html>")
            elif failure == "wrong shape":
                index.respond(200, json={"files": 3})
            elif failure == "no master":
                index.respond(200, json=index_body(NOW, name="other-data.csv"))
            elif failure == "bad time":
                body = index_body(NOW)
                body[1]["FILE_MTIME"] = "yesterday"
                index.respond(200, json=body)
            else:
                index.mock(side_effect=httpx.ConnectError("down"))
            with caplog.at_level("WARNING", logger="stams.sources"):
                await later_source().fetch(later)
    assert group.call_count == 1
    assert "index" in caplog.text


async def test_index_is_not_requested_without_a_stale_cache(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client, respx.mock(assert_all_called=False) as router:
        index = router.get(INDEX).respond(200, json=[])
        router.get(BASE).respond(200, text=CSV)
        await make_source("amateur").fetch(make_fetcher(tmp_path, client))
    assert index.call_count == 0


async def test_future_dated_cache_is_downloaded_not_reused(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client:
        fetcher = make_fetcher(tmp_path, client)
        with respx.mock() as router:
            router.get(BASE).respond(200, text=CSV)
            await make_source("amateur").fetch(fetcher)
        future = (NOW + timedelta(hours=5)).timestamp()
        os.utime(tmp_path / "celestrak-amateur.txt", (future, future))
        with respx.mock(assert_all_called=False) as router:
            group = router.get(BASE).respond(200, text=CSV)
            router.get(INDEX).respond(200, json=index_body(NOW - timedelta(minutes=5)))
            await make_source("amateur").fetch(fetcher)
    assert group.call_count == 1


async def test_reused_group_is_dated_by_the_index_observation(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client:
        later = await stale_setup(tmp_path, client)
        index_time = (NOW + timedelta(hours=2)).timestamp()
        (tmp_path / "celestrak-index.txt").write_text(json.dumps(index_body(NOW)))
        os.utime(tmp_path / "celestrak-index.txt", (index_time, index_time))
        with respx.mock(assert_all_called=False) as router:
            router.get(BASE).respond(200, text=CSV)
            await later_source().fetch(later)
        assert later.cache_age("celestrak-amateur") == timedelta(hours=1)


async def test_index_403_halts_before_any_group_request(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client:
        later = await stale_setup(tmp_path, client)
        with respx.mock(assert_all_called=False) as router:
            group = router.get(BASE).respond(200, text=CSV)
            router.get(INDEX).respond(403)
            with pytest.raises(SourceHalted) as raised:
                await later_source().fetch(later)
    assert raised.value.status_code == 403
    assert group.call_count == 0
