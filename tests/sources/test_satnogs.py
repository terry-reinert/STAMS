import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from pydantic import BaseModel

from stams.sources.base import PoliteFetcher, SourceHalted
from stams.sources.registry import ELEMENT_SOURCES, TRANSPONDER_SOURCES, load_plugins
from stams.sources.satnogs import (
    SatnogsSettings,
    SatnogsTleSource,
    SatnogsTransmitterSource,
    transmitter_to_transponder,
)

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
FIXTURES = Path(__file__).parent.parent / "fixtures"
TRANSMITTERS_TEXT = (FIXTURES / "satnogs_transmitters_sample.json").read_text()
TRANSMITTERS: list[dict[str, Any]] = json.loads(TRANSMITTERS_TEXT)
TLE_TEXT = (FIXTURES / "satnogs_tle_sample.json").read_text()
TLES: list[dict[str, Any]] = json.loads(TLE_TEXT)
BASE = "https://db.satnogs.org/api"
LINEAR, FM, BEACON, INACTIVE, INVALID, UNCONFIRMED = TRANSMITTERS[:6]


def make_fetcher(tmp_path: Path, client: httpx.AsyncClient) -> PoliteFetcher:
    return PoliteFetcher(tmp_path, client, "stams-test/1.0", now=lambda: NOW)


def test_transmitter_mapping_inverting_linear() -> None:
    transponder = transmitter_to_transponder(LINEAR, NOW)
    assert transponder.uuid == LINEAR["uuid"]
    assert transponder.norad_id == 40967
    assert transponder.kind == "transponder"
    assert transponder.inverting is True
    assert (transponder.uplink_low_hz, transponder.uplink_high_hz) == (435150000, 435130000)
    assert (transponder.downlink_low_hz, transponder.downlink_high_hz) == (145950000, 145970000)
    assert transponder.uplink_mode == "CW"
    assert transponder.downlink_mode == "SSB"
    assert transponder.status == "active"
    assert transponder.source == "satnogs"
    assert transponder.callsign is None


def test_transmitter_mapping_fm_tone_extracted() -> None:
    transponder = transmitter_to_transponder(FM, NOW)
    assert transponder.subtone_hz == 67.0
    assert transponder.kind == "transceiver"
    assert transponder.inverting is False


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("1200.0 Hz AFSK", None),
        ("9600.0 Hz GMSK", None),
        ("FM voice 67.0 Hz", 67.0),
        ("67.0Hz", 67.0),
        ("tones 67.0 Hz and 88.5 Hz", 67.0),
        ("no tone here", None),
    ],
)
def test_subtone_extraction_bounded_to_ctcss_range(
    description: str, expected: float | None
) -> None:
    record = FM | {"description": description}
    assert transmitter_to_transponder(record, NOW).subtone_hz == expected


def test_null_status_treated_as_active() -> None:
    record = LINEAR | {"status": None}
    assert transmitter_to_transponder(record, NOW).status == "active"


def test_transmitter_mapping_beacon_has_no_uplink() -> None:
    transponder = transmitter_to_transponder(BEACON, NOW)
    assert transponder.kind == "transmitter"
    assert transponder.uplink_low_hz is None
    assert transponder.uplink_high_hz is None
    assert transponder.uplink_mode is None
    assert transponder.baud == 1200.0
    assert transponder.subtone_hz is None


def test_transmitter_mapping_inactive_status_kept() -> None:
    assert transmitter_to_transponder(INACTIVE, NOW).status == "inactive"


def test_unknown_type_maps_to_transmitter_and_missing_invert_is_false() -> None:
    record = {k: v for k, v in LINEAR.items() if k != "invert"} | {"type": "Beacon"}
    transponder = transmitter_to_transponder(record, NOW)
    assert transponder.kind == "transmitter"
    assert transponder.inverting is False


def test_missing_norad_id_raises_value_error() -> None:
    record = {k: v for k, v in LINEAR.items() if k != "norad_cat_id"}
    with pytest.raises(ValueError, match="norad_cat_id"):
        transmitter_to_transponder(record, NOW)


async def test_invalid_status_dropped(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(f"{BASE}/transmitters/").respond(200, json=TRANSMITTERS)
        records, report = await SatnogsTransmitterSource(SatnogsSettings(), now=lambda: NOW).fetch(
            make_fetcher(tmp_path, client)
        )
    uuids = {r.uuid for r in records}
    assert INVALID["uuid"] not in uuids
    assert INACTIVE["uuid"] in uuids
    assert UNCONFIRMED["uuid"] in uuids
    assert len(records) == report.records == 7
    assert report.skipped == []


async def test_malformed_transmitter_skipped_with_uuid_in_report(tmp_path: Path) -> None:
    bad_freq = LINEAR | {"uuid": "bad-freq", "downlink_low": "abc"}
    no_norad = {k: v for k, v in FM.items() if k != "norad_cat_id"} | {"uuid": "no-norad"}
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(f"{BASE}/transmitters/").respond(200, json=[bad_freq, no_norad, BEACON])
        records, report = await SatnogsTransmitterSource(SatnogsSettings(), now=lambda: NOW).fetch(
            make_fetcher(tmp_path, client)
        )
    assert [r.uuid for r in records] == [BEACON["uuid"]]
    assert report.records == 1
    assert len(report.skipped) == 2
    assert "bad-freq" in report.skipped[0]
    assert "no-norad" in report.skipped[1]


async def test_tle_source_parses_three_line_records(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(f"{BASE}/tle/").respond(200, json=TLES)
        records, report = await SatnogsTleSource(SatnogsSettings(), now=lambda: NOW).fetch(
            make_fetcher(tmp_path, client)
        )
    assert report.records == len(records) == 3
    assert report.skipped == []
    assert {r.norad_id for r in records} == {25544, 43770, 40967}
    assert {r.source for r in records} == {"satnogs"}
    assert {r.fetched_at for r in records} == {NOW}
    assert "ISS (ZARYA)" in {r.object_name for r in records}


async def test_tle_record_missing_a_line_is_skipped_with_report(tmp_path: Path) -> None:
    broken = {k: v for k, v in TLES[0].items() if k != "tle2"}
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(f"{BASE}/tle/").respond(200, json=[broken, TLES[1]])
        records, report = await SatnogsTleSource(SatnogsSettings(), now=lambda: NOW).fetch(
            make_fetcher(tmp_path, client)
        )
    assert [r.norad_id for r in records] == [43770]
    assert report.records == 1
    assert len(report.skipped) == 1
    assert "25544" in report.skipped[0]


async def test_requests_carry_service_filter(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client, respx.mock() as router:
        tx_route = router.get(f"{BASE}/transmitters/").respond(200, json=[])
        tle_route = router.get(f"{BASE}/tle/").respond(200, json=[])
        fetcher = make_fetcher(tmp_path, client)
        await SatnogsTransmitterSource(SatnogsSettings(), now=lambda: NOW).fetch(fetcher)
        await SatnogsTleSource(SatnogsSettings(), now=lambda: NOW).fetch(fetcher)
    tx_url = tx_route.calls.last.request.url
    assert tx_url.params["format"] == "json"
    assert tx_url.params["service"] == "Amateur"
    assert tle_route.calls.last.request.url.params["format"] == "json"


async def test_second_call_within_interval_hits_cache(tmp_path: Path) -> None:
    source = SatnogsTransmitterSource(SatnogsSettings(), now=lambda: NOW)
    async with httpx.AsyncClient() as client, respx.mock() as router:
        route = router.get(f"{BASE}/transmitters/").respond(200, json=TRANSMITTERS)
        fetcher = make_fetcher(tmp_path, client)
        await source.fetch(fetcher)
        await source.fetch(fetcher)
        stale = PoliteFetcher(
            tmp_path, client, "stams-test/1.0", now=lambda: NOW + timedelta(hours=24)
        )
        await source.fetch(stale)
    assert route.call_count == 2


async def test_non_list_body_halts_nothing_but_raises_value_error(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(f"{BASE}/transmitters/").respond(200, json={"detail": "oops"})
        with pytest.raises(ValueError, match="JSON list"):
            await SatnogsTransmitterSource(SatnogsSettings(), now=lambda: NOW).fetch(
                make_fetcher(tmp_path, client)
            )


async def test_429_halts_source(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(f"{BASE}/tle/").respond(429)
        with pytest.raises(SourceHalted):
            await SatnogsTleSource(SatnogsSettings(), now=lambda: NOW).fetch(
                make_fetcher(tmp_path, client)
            )


def test_defaults_and_intervals() -> None:
    settings = SatnogsSettings()
    assert (settings.base_url, settings.service) == (BASE, "Amateur")
    assert SatnogsTleSource(settings).name == "satnogs_tle"
    assert SatnogsTransmitterSource(settings).name == "satnogs_transmitters"
    assert SatnogsTleSource.interval == timedelta(hours=24)
    assert SatnogsTransmitterSource.interval == timedelta(hours=24)


class OtherSettings(BaseModel):
    pass


def test_wrong_settings_type_rejected() -> None:
    with pytest.raises(TypeError, match="SatnogsSettings"):
        SatnogsTleSource(OtherSettings())


def test_element_entry_point_registered() -> None:
    assert load_plugins(ELEMENT_SOURCES)["satnogs_tle"] is SatnogsTleSource


def test_transponder_entry_point_registered() -> None:
    assert load_plugins(TRANSPONDER_SOURCES)["satnogs_transmitters"] is SatnogsTransmitterSource


async def test_non_list_body_raises_and_is_not_cached(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(f"{BASE}/tle/").respond(200, json={"detail": "oops"})
        fetcher = make_fetcher(tmp_path, client)
        with pytest.raises(ValueError, match="expected a JSON list"):
            await SatnogsTleSource(SatnogsSettings(), now=lambda: NOW).fetch(fetcher)
        assert fetcher.cache_age("satnogs-tle") is None


async def test_non_list_transmitter_body_is_not_cached(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(f"{BASE}/transmitters/").respond(200, text="not json")
        fetcher = make_fetcher(tmp_path, client)
        with pytest.raises(ValueError, match="Expecting value"):
            await SatnogsTransmitterSource(SatnogsSettings(), now=lambda: NOW).fetch(fetcher)
        assert fetcher.cache_age("satnogs-transmitters") is None


async def test_tle_name_with_newline_skips_only_that_record(tmp_path: Path) -> None:
    tainted = {**TLES[0], "tle0": f"{TLES[0]['tle0']}\n{TLES[1]['tle1']}\n{TLES[1]['tle2']}"}
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(f"{BASE}/tle/").respond(200, json=[tainted, TLES[1]])
        records, report = await SatnogsTleSource(SatnogsSettings(), now=lambda: NOW).fetch(
            make_fetcher(tmp_path, client)
        )
    assert len(records) == 1
    assert records[0].norad_id == TLES[1]["norad_cat_id"]
    assert len(report.skipped) == 1


async def test_tle_name_with_line_prefix_skips_only_that_record(tmp_path: Path) -> None:
    tainted = {**TLES[0], "tle0": "1 NOT A NAME"}
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(f"{BASE}/tle/").respond(200, json=[tainted, TLES[1]])
        records, report = await SatnogsTleSource(SatnogsSettings(), now=lambda: NOW).fetch(
            make_fetcher(tmp_path, client)
        )
    assert [r.norad_id for r in records] == [TLES[1]["norad_cat_id"]]
    assert len(report.skipped) == 1


async def test_non_object_records_are_skipped_not_fatal(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as client, respx.mock() as router:
        router.get(f"{BASE}/tle/").respond(200, json=[7, TLES[0], None])
        router.get(f"{BASE}/transmitters/").respond(200, json=["x", LINEAR])
        fetcher = make_fetcher(tmp_path, client)
        elements, tle_report = await SatnogsTleSource(SatnogsSettings(), now=lambda: NOW).fetch(
            fetcher
        )
        transponders, tx_report = await SatnogsTransmitterSource(
            SatnogsSettings(), now=lambda: NOW
        ).fetch(fetcher)
    assert len(elements) == 1
    assert len(tle_report.skipped) == 2
    assert len(transponders) == 1
    assert len(tx_report.skipped) == 1
