from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx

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
