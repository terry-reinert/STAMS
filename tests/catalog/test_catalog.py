"""Tests for catalog merging, overrides, and search against a real SQLite store."""

from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest

from stams.catalog.catalog import Catalog, apply_override
from stams.catalog.models import Transponder
from stams.catalog.store import CatalogStore
from stams.config import Location, SatelliteConfig, Settings, TransponderOverride
from stams.db import open_db
from tests.catalog.test_store import make_elements, make_transponder

ISS = 25544


def make_settings(*satellites: SatelliteConfig) -> Settings:
    location = Location(name="home", latitude=0.0, longitude=0.0, elevation_m=0.0)
    return Settings(location=location, satellites=list(satellites))


def make_catalog(store: CatalogStore, *satellites: SatelliteConfig) -> Catalog:
    settings = make_settings(*satellites)
    return Catalog(store, lambda: settings)


def transponder(uuid: str, **changes: object) -> Transponder:
    return make_transponder(uuid=uuid).model_copy(update=changes)


async def store_transponders(store: CatalogStore, records: list[Transponder]) -> None:
    for source in {record.source for record in records}:
        mine = [record for record in records if record.source == source]
        await store.upsert_transponders(mine, source=source)


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[CatalogStore]:
    db = await open_db(tmp_path / "stams.db")
    try:
        yield CatalogStore(db)
    finally:
        await db.close()


def test_apply_override_replaces_only_set_fields() -> None:
    base = transponder("t-1")
    result = apply_override(base, TransponderOverride(uuid="t-1", callsign="W1AW", inverting=False))
    assert (result.callsign, result.inverting) == ("W1AW", False)
    assert result.subtone_hz == base.subtone_hz
    assert result.description == base.description


def test_configs_maps_every_configured_satellite_by_catalog_number(
    store: CatalogStore,
) -> None:
    enabled = SatelliteConfig(norad_id=ISS, priority=2)
    disabled = SatelliteConfig(norad_id=7530, enabled=False)
    assert make_catalog(store, enabled, disabled).configs() == {ISS: enabled, 7530: disabled}


async def test_override_replaces_single_field(store: CatalogStore) -> None:
    await store.upsert_elements([make_elements()], source="alpha")
    await store_transponders(store, [transponder("t-1")])
    config = SatelliteConfig(
        norad_id=ISS, transponders=[TransponderOverride(uuid="t-1", status="inactive")]
    )
    sat = await make_catalog(store, config).satellite(ISS)
    assert sat is not None
    assert sat.transponders[0].status == "inactive"
    assert sat.transponders[0].description == "Linear"


async def test_je9pel_merges_into_matching_satnogs_record(store: CatalogStore) -> None:
    await store.upsert_elements([make_elements()], source="alpha")
    await store_transponders(
        store,
        [
            transponder("sn-1", subtone_hz=None, downlink_low_hz=435_800_000),
            transponder(
                "je9pel:1:0:435800000:ssb",
                source="je9pel",
                callsign="AB1CD",
                subtone_hz=88.5,
                downlink_low_hz=435_803_000,
            ),
        ],
    )
    sat = await make_catalog(store, SatelliteConfig(norad_id=ISS)).satellite(ISS)
    assert sat is not None
    assert len(sat.transponders) == 1
    assert (sat.transponders[0].callsign, sat.transponders[0].subtone_hz) == ("AB1CD", 88.5)
    assert sat.transponders[0].source == "catalog-a"


async def test_je9pel_does_not_overwrite_existing_values(store: CatalogStore) -> None:
    await store_transponders(
        store,
        [
            transponder("sn-1", callsign="KEEP", subtone_hz=67.0),
            transponder(
                "je9pel:1:0:435800000:ssb", source="je9pel", callsign="OTHER", subtone_hz=88.5
            ),
        ],
    )
    sat = await make_catalog(store, SatelliteConfig(norad_id=ISS)).satellite(ISS)
    assert sat is not None
    assert (sat.transponders[0].callsign, sat.transponders[0].subtone_hz) == ("KEEP", 67.0)


async def test_je9pel_unmatched_stays_separate(store: CatalogStore) -> None:
    await store_transponders(
        store,
        [
            transponder("sn-1"),
            transponder("je9pel:1:0:435800000:ssb", source="je9pel", downlink_low_hz=435_810_000),
        ],
    )
    sat = await make_catalog(store, SatelliteConfig(norad_id=ISS)).satellite(ISS)
    assert sat is not None
    assert sorted(t.uuid for t in sat.transponders) == ["je9pel:1:0:435800000:ssb", "sn-1"]


async def test_enabled_satellite_without_active_transponder_is_not_trackable(
    store: CatalogStore,
) -> None:
    await store.upsert_elements([make_elements()], source="alpha")
    await store_transponders(store, [transponder("t-1", status="inactive")])
    [sat] = await make_catalog(store, SatelliteConfig(norad_id=ISS)).enabled()
    assert not sat.trackable


async def test_trackable_needs_elements_and_active_transponder(store: CatalogStore) -> None:
    await store_transponders(store, [transponder("t-1")])
    [sat] = await make_catalog(store, SatelliteConfig(norad_id=ISS)).enabled()
    assert sat.elements is None
    assert not sat.trackable
    await store.upsert_elements([make_elements()], source="alpha")
    [sat] = await make_catalog(store, SatelliteConfig(norad_id=ISS)).enabled()
    assert sat.trackable


async def test_default_transponder_prefers_config_then_uplink_capable(
    store: CatalogStore,
) -> None:
    await store_transponders(
        store,
        [
            transponder("a-beacon", uplink_low_hz=None, uplink_high_hz=None),
            transponder("b-linear"),
            transponder("c-other"),
        ],
    )
    plain = await make_catalog(store, SatelliteConfig(norad_id=ISS)).satellite(ISS)
    assert plain is not None
    assert plain.default_transponder is not None
    assert plain.default_transponder.uuid == "b-linear"
    chosen = await make_catalog(
        store, SatelliteConfig(norad_id=ISS, default_transponder="c-other")
    ).satellite(ISS)
    assert chosen is not None
    assert chosen.default_transponder is not None
    assert chosen.default_transponder.uuid == "c-other"


async def test_default_transponder_falls_back_to_first_active_then_none(
    store: CatalogStore,
) -> None:
    await store_transponders(
        store,
        [
            transponder("a", status="inactive"),
            transponder("b", uplink_low_hz=None, uplink_high_hz=None),
        ],
    )
    sat = await make_catalog(store, SatelliteConfig(norad_id=ISS)).satellite(ISS)
    assert sat is not None
    assert sat.default_transponder is not None
    assert sat.default_transponder.uuid == "b"
    await store_transponders(store, [transponder("b", status="inactive")])
    sat = await make_catalog(store, SatelliteConfig(norad_id=ISS)).satellite(ISS)
    assert sat is not None
    assert sat.default_transponder is None


async def test_enabled_includes_configured_satellite_without_elements(
    store: CatalogStore,
) -> None:
    sats = await make_catalog(
        store, SatelliteConfig(norad_id=99999), SatelliteConfig(norad_id=ISS, enabled=False)
    ).enabled()
    assert [(s.norad_id, s.name, s.elements) for s in sats] == [(99999, "NORAD 99999", None)]


async def test_satellite_unknown_is_none_and_known_unconfigured_is_disabled(
    store: CatalogStore,
) -> None:
    catalog = make_catalog(store)
    assert await catalog.satellite(ISS) is None
    await store.upsert_elements([make_elements()], source="alpha")
    sat = await catalog.satellite(ISS)
    assert sat is not None
    assert (sat.name, sat.config.enabled) == ("ISS (ZARYA)", False)


async def test_search_matches_name_and_number(store: CatalogStore) -> None:
    await store.upsert_elements(
        [make_elements(), make_elements(norad_id=7530, name="AO-7", source="alpha")],
        source="alpha",
    )
    catalog = make_catalog(store, SatelliteConfig(norad_id=7530), SatelliteConfig(norad_id=99999))
    assert [s.norad_id for s in await catalog.search("zarya", enabled_only=False)] == [ISS]
    assert [s.norad_id for s in await catalog.search("7530", enabled_only=False)] == [7530]
    assert [s.norad_id for s in await catalog.search("ao", enabled_only=True)] == [7530]
    assert [s.norad_id for s in await catalog.search("9999", enabled_only=True)] == [99999]
    assert await catalog.search("zarya", enabled_only=True) == []


async def test_search_empty_query_uses_bulk_queries(
    store: CatalogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    await store.upsert_elements(
        [make_elements(norad_id=1), make_elements(norad_id=2)], source="alpha"
    )
    calls = {"latest_elements": 0, "all_latest_elements": 0, "transponders_for": 0}
    for name in calls:
        original: Callable[..., object] = getattr(store, name)

        def counted(
            *args: object, _name: str = name, _original: Callable[..., object] = original
        ) -> object:
            calls[_name] += 1
            return _original(*args)

        monkeypatch.setattr(store, name, counted)
    found = await make_catalog(store).search("", enabled_only=False)
    assert [s.norad_id for s in found] == [1, 2]
    assert calls == {"latest_elements": 0, "all_latest_elements": 1, "transponders_for": 0}


async def test_search_result_matches_per_satellite_view(store: CatalogStore) -> None:
    await store.upsert_elements(
        [make_elements(norad_id=ISS), make_elements(norad_id=7, name="B")], source="alpha"
    )
    await store_transponders(
        store,
        [
            transponder("t-1"),
            transponder("sn-1", subtone_hz=None, downlink_low_hz=435_800_000),
            transponder(
                "je9pel:1",
                source="je9pel",
                callsign="AB1CD",
                downlink_low_hz=435_803_000,
            ),
            transponder("t-7", norad_id=7),
        ],
    )
    configs = (
        SatelliteConfig(
            norad_id=ISS, transponders=[TransponderOverride(uuid="t-1", status="inactive")]
        ),
        SatelliteConfig(norad_id=99, enabled=True),
    )
    catalog = make_catalog(store, *configs)
    found = await catalog.search("", enabled_only=False)
    assert [s.norad_id for s in found] == [7, 99, ISS]
    for satellite in found:
        assert satellite == await catalog.satellite(satellite.norad_id)
