from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx

from stams.catalog.models import Transponder
from stams.sources.amsat import AmsatSettings
from stams.sources.base import PoliteFetcher, SourceHalted
from stams.sources.je9pel import Je9pelSettings, Je9pelSource, parse_je9pel_row
from stams.sources.registry import TRANSPONDER_SOURCES, load_plugins

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
CSV = (Path(__file__).parent.parent / "fixtures" / "je9pel_sample.csv").read_text()
URL = Je9pelSettings().url


def row(line: str, index: int = 0) -> Transponder | None:
    return parse_je9pel_row(line.split(";"), NOW, index=index)


def parsed(line: str) -> Transponder:
    result = row(line)
    assert result is not None
    return result


def make_fetcher(tmp_path: Path, client: httpx.AsyncClient) -> PoliteFetcher:
    return PoliteFetcher(tmp_path, client, "stams-test/1.0", now=lambda: NOW)


def test_je9pel_range_to_hz() -> None:
    t = parsed("AO-7;7530;432.125-432.175;145.975-145.925;145.9775;SSB/CW;;active")
    assert (t.uplink_low_hz, t.uplink_high_hz) == (432_125_000, 432_175_000)
    assert (t.downlink_low_hz, t.downlink_high_hz) == (145_925_000, 145_975_000)
    assert t.kind == "transponder"
    assert t.uuid == "je9pel:7530:0"
    assert t.source == "je9pel"
    assert t.uplink_mode == t.downlink_mode == "SSB/CW"
    assert t.description == "AO-7 SSB/CW"
    assert t.callsign is None
    assert t.status == "active"


def test_je9pel_inverting_detected_from_descending_downlink() -> None:
    assert parsed("AO-7;7530;432.125-432.175;145.975-145.925;;SSB;;active").inverting
    assert not parsed("FO-29;24278;145.900-146.000;435.800-435.900;;SSB;;active").inverting
    assert not parsed("X;1;145.9;145.975;;FM;;active").inverting


def test_je9pel_row_without_norad_skipped() -> None:
    assert row("NoNorad;;145.800;437.800;;FM;;active") is None
    assert row("Bad;abc;145.800;437.800;;FM;;active") is None


def test_je9pel_beacon_only_row_is_transmitter() -> None:
    t = parsed("CAS-3H;50466;;;145.935;CW;BA1BIT;active")
    assert t.kind == "transmitter"
    assert t.uplink_low_hz is None
    assert t.downlink_low_hz == t.downlink_high_hz == 145_935_000
    assert t.callsign == "BA1BIT"


def test_je9pel_slash_list_takes_first() -> None:
    t = parsed("XW-2A;40903;435.030/150;145.640-145.660;;CW;;active")
    assert (t.uplink_low_hz, t.uplink_high_hz) == (435_030_000, 435_030_000)


def test_je9pel_short_row_padded() -> None:
    t = parsed("Short;99999;145.500")
    assert t.uplink_low_hz == 145_500_000
    assert t.kind == "transmitter"
    assert t.status == "active"
    assert t.uplink_mode is None
    assert t.description == "Short"


def test_je9pel_status_inactive() -> None:
    assert parsed("Dead;12345;145.200;435.300;;FM;;inactive").status == "inactive"
    assert parsed("Dead;12345;145.200;435.300;;FM;;Active (partial)").status == "active"


def test_je9pel_row_without_any_frequency_skipped() -> None:
    assert row("Silent;123;;;;FM;;active") is None


async def test_fetch_collects_rows_with_line_index(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(URL).respond(200, content=CSV.encode("latin-1"))
        records, report = await Je9pelSource(Je9pelSettings()).fetch(make_fetcher(tmp_path, client))
    assert [t.norad_id for t in records] == [7530, 24278, 50466, 40903, 12345, 99999]
    assert records[0].uuid == "je9pel:7530:0"
    assert records[2].uuid == "je9pel:50466:2"
    assert report.records == len(records)


async def test_fetch_ignores_blank_lines(tmp_path: Path) -> None:
    body = "\n" + CSV + "\n\n"
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(URL).respond(200, text=body)
        records, _ = await Je9pelSource(Je9pelSettings()).fetch(make_fetcher(tmp_path, client))
    assert len(records) == 6


async def test_fetch_cached_for_a_week(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client, respx.mock() as router:
        route = router.get(URL).respond(200, text=CSV)
        source = Je9pelSource(Je9pelSettings())
        await source.fetch(make_fetcher(tmp_path, client))
        await source.fetch(make_fetcher(tmp_path, client))
        later = NOW + timedelta(days=7)
        await source.fetch(PoliteFetcher(tmp_path, client, "stams-test/1.0", now=lambda: later))
    assert route.call_count == 2


async def test_fetch_halts_on_403(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(URL).respond(403)
        with pytest.raises(SourceHalted):
            await Je9pelSource(Je9pelSettings()).fetch(make_fetcher(tmp_path, client))


def test_defaults_and_interval() -> None:
    assert Je9pelSource.name == "je9pel"
    assert Je9pelSource.interval == timedelta(days=7)
    assert Je9pelSource.settings_model is Je9pelSettings


def test_rejects_wrong_settings() -> None:
    with pytest.raises(TypeError):
        Je9pelSource(AmsatSettings())


def test_entry_point_registered() -> None:
    assert load_plugins(TRANSPONDER_SOURCES)["je9pel"] is Je9pelSource
