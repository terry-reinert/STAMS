import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx

from stams.sources.amsat import AmsatSettings, AmsatSource
from stams.sources.base import PoliteFetcher, SourceHalted
from stams.sources.je9pel import Je9pelSettings
from stams.sources.registry import ELEMENT_SOURCES, load_plugins

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
FIXTURES = Path(__file__).parent.parent / "fixtures"
TLE = (FIXTURES / "nasabare_sample.txt").read_text()
OMM = (FIXTURES / "celestrak_amateur_sample.json").read_text()
TLE_URL = AmsatSettings().tle_url
OMM_URL = "https://example.invalid/amsat/omm.json"


def make_fetcher(tmp_path: Path, client: httpx.AsyncClient) -> PoliteFetcher:
    return PoliteFetcher(tmp_path, client, "stams-test/1.0", now=lambda: NOW)


async def test_amsat_parses_nasabare(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(TLE_URL).respond(200, text=TLE)
        records, report = await AmsatSource(AmsatSettings(), now=lambda: NOW).fetch(
            make_fetcher(tmp_path, client)
        )
    assert report.records == len(records) > 0
    assert {r.source for r in records} == {"amsat"}
    assert {r.fetched_at for r in records} == {NOW}
    assert {25544, 27607} <= {r.norad_id for r in records}


async def test_amsat_omm_feed_optional(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client, respx.mock(assert_all_called=False) as router:
        tle = router.get(TLE_URL).respond(200, text=TLE)
        omm = router.get(OMM_URL).respond(200, text=OMM)
        await AmsatSource(AmsatSettings()).fetch(make_fetcher(tmp_path, client))
    assert tle.call_count == 1
    assert omm.call_count == 0


async def test_amsat_omm_records_merged_when_set(tmp_path: Path) -> None:
    settings = AmsatSettings(omm_url=OMM_URL)
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(TLE_URL).respond(200, text=TLE)
        router.get(OMM_URL).respond(200, text=OMM)
        records, report = await AmsatSource(settings, now=lambda: NOW).fetch(
            make_fetcher(tmp_path, client)
        )
    tle_count = len([line for line in TLE.splitlines() if line.startswith("1 ")])
    omm_count = len(json.loads(OMM))
    assert len(records) == report.records
    assert report.records >= tle_count + omm_count - len(report.skipped)
    assert len(records) > tle_count


async def test_amsat_skipped_lines_prefixed_by_feed(tmp_path: Path) -> None:
    settings = AmsatSettings(omm_url=OMM_URL)
    bad_omm = json.dumps([{"OBJECT_NAME": "BROKEN"}])
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(TLE_URL).respond(200, text=TLE + "garbage line\n")
        router.get(OMM_URL).respond(200, text=bad_omm)
        _, report = await AmsatSource(settings).fetch(make_fetcher(tmp_path, client))
    assert any(line.startswith("tle: ") for line in report.skipped)
    assert any(line.startswith("omm: ") for line in report.skipped)


async def test_amsat_unparseable_omm_propagates(tmp_path: Path) -> None:
    settings = AmsatSettings(omm_url=OMM_URL)
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(TLE_URL).respond(200, text=TLE)
        router.get(OMM_URL).respond(200, text="<html>not json</html>")
        with pytest.raises(ValueError, match="Expecting value"):
            await AmsatSource(settings).fetch(make_fetcher(tmp_path, client))


async def test_amsat_403_halts(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(TLE_URL).respond(403)
        with pytest.raises(SourceHalted):
            await AmsatSource(AmsatSettings()).fetch(make_fetcher(tmp_path, client))


async def test_amsat_cached_for_a_day(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client, respx.mock() as router:
        route = router.get(TLE_URL).respond(200, text=TLE)
        source = AmsatSource(AmsatSettings())
        fetcher = make_fetcher(tmp_path, client)
        await source.fetch(fetcher)
        await source.fetch(fetcher)
        later = NOW + timedelta(hours=24)
        await source.fetch(PoliteFetcher(tmp_path, client, "stams-test/1.0", now=lambda: later))
    assert route.call_count == 2


def test_defaults_and_interval() -> None:
    assert AmsatSettings().tle_url == "https://www.amsat.org/tle/current/nasabare.txt"
    assert AmsatSettings().omm_url is None
    assert AmsatSource.name == "amsat"
    assert AmsatSource.interval == timedelta(hours=24)
    assert AmsatSource.settings_model is AmsatSettings


def test_rejects_wrong_settings() -> None:
    with pytest.raises(TypeError):
        AmsatSource(Je9pelSettings())


def test_entry_point_registered() -> None:
    assert load_plugins(ELEMENT_SOURCES)["amsat"] is AmsatSource
