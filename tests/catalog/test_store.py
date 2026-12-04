"""Tests for the catalog store against a real SQLite file."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from stams.catalog.models import ElementSet, SourceStatus, Transponder
from stams.catalog.store import CatalogStore
from stams.db import open_db

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def make_elements(
    *,
    norad_id: int = 25544,
    source: str = "alpha",
    epoch: datetime = T0,
    fetched_at: datetime = T0,
    name: str = "ISS (ZARYA)",
) -> ElementSet:
    return ElementSet(
        object_name=name,
        norad_id=norad_id,
        object_id="1998-067A",
        epoch=epoch,
        mean_motion=15.5,
        eccentricity=0.0005,
        inclination=51.6,
        ra_of_asc_node=10.0,
        arg_of_pericenter=20.0,
        mean_anomaly=30.0,
        ephemeris_type=0,
        classification_type="U",
        element_set_no=999,
        rev_at_epoch=1000,
        bstar=0.0001,
        mean_motion_dot=0.0002,
        mean_motion_ddot=0.0,
        source=source,
        fetched_at=fetched_at,
    )


def make_transponder(
    uuid: str = "t-1",
    norad_id: int = 25544,
    uplink_low_hz: int | None = 145_900_000,
    uplink_high_hz: int | None = 146_000_000,
) -> Transponder:
    return Transponder(
        uuid=uuid,
        norad_id=norad_id,
        description="Linear",
        kind="transponder",
        uplink_low_hz=uplink_low_hz,
        uplink_high_hz=uplink_high_hz,
        downlink_low_hz=435_800_000,
        downlink_high_hz=None,
        uplink_mode="LSB",
        downlink_mode="USB",
        inverting=True,
        baud=None,
        subtone_hz=67.0,
        callsign=None,
        status="active",
        source="catalog-a",
    )


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[CatalogStore]:
    db = await open_db(tmp_path / "stams.db")
    try:
        yield CatalogStore(db)
    finally:
        await db.close()


async def test_latest_elements_prefers_newest_epoch_across_sources(store: CatalogStore) -> None:
    await store.upsert_elements(
        [make_elements(source="alpha", epoch=T0, fetched_at=T0 + timedelta(hours=5))],
        source="alpha",
    )
    await store.upsert_elements(
        [make_elements(source="beta", epoch=T0 + timedelta(hours=1), fetched_at=T0)],
        source="beta",
    )
    latest = await store.latest_elements(25544)
    assert latest is not None
    assert latest.source == "beta"


async def test_latest_elements_tie_prefers_newest_fetch(store: CatalogStore) -> None:
    await store.upsert_elements([make_elements(source="alpha", fetched_at=T0)], source="alpha")
    await store.upsert_elements(
        [make_elements(source="beta", fetched_at=T0 + timedelta(minutes=10))], source="beta"
    )
    latest = await store.latest_elements(25544)
    assert latest is not None
    assert latest.source == "beta"


async def test_latest_elements_unknown_satellite_is_none(store: CatalogStore) -> None:
    assert await store.latest_elements(1) is None


async def test_upsert_elements_replaces_same_source(store: CatalogStore) -> None:
    assert await store.upsert_elements([make_elements()], source="alpha") == 1
    changed = make_elements().model_copy(update={"inclination": 52.0})
    await store.upsert_elements([changed], source="alpha")
    latest = await store.latest_elements(25544)
    assert latest is not None
    assert latest.inclination == 52.0
    async with store.db.execute("SELECT COUNT(*) FROM elements") as cur:
        row = await cur.fetchone()
    assert row is not None
    assert row[0] == 1


async def test_upsert_elements_removes_satellites_missing_from_the_fetch(
    store: CatalogStore,
) -> None:
    await store.upsert_elements(
        [make_elements(norad_id=1), make_elements(norad_id=2, name="TWO")], source="alpha"
    )
    await store.upsert_elements([make_elements(norad_id=2, name="TWO")], source="alpha")
    assert await store.latest_elements(1) is None
    assert await store.latest_elements(2) is not None
    assert [n for n, _ in await store.known_satellites()] == [1, 2]


async def test_upsert_elements_leaves_other_sources_alone(store: CatalogStore) -> None:
    await store.upsert_elements([make_elements(norad_id=1, source="beta")], source="beta")
    await store.upsert_elements([make_elements(norad_id=2)], source="alpha")
    await store.upsert_elements([make_elements(norad_id=3)], source="alpha")
    assert await store.latest_elements(1) is not None
    assert await store.latest_elements(2) is None


async def test_upsert_elements_drop_keeps_other_sources_row_for_the_same_satellite(
    store: CatalogStore,
) -> None:
    await store.upsert_elements([make_elements(norad_id=1, source="alpha")], source="alpha")
    await store.upsert_elements([make_elements(norad_id=1, source="beta")], source="beta")
    await store.upsert_elements([make_elements(norad_id=2, source="alpha")], source="alpha")
    latest = await store.latest_elements(1)
    assert latest is not None
    assert latest.source == "beta"
    async with store.db.execute("SELECT source FROM elements WHERE norad_id = 1") as cursor:
        assert await cursor.fetchall() == [("beta",)]


async def test_upsert_elements_empty_fetch_removes_nothing(store: CatalogStore) -> None:
    await store.upsert_elements([make_elements(norad_id=1)], source="alpha")
    assert await store.upsert_elements([], source="alpha") == 0
    assert await store.latest_elements(1) is not None


async def test_upsert_elements_rejects_record_from_another_source(store: CatalogStore) -> None:
    await store.upsert_elements([make_elements(norad_id=1)], source="alpha")
    with pytest.raises(ValueError, match="'beta', not 'alpha'"):
        await store.upsert_elements([make_elements(norad_id=2, source="beta")], source="alpha")
    assert await store.latest_elements(2) is None
    assert await store.latest_elements(1) is not None


async def test_writes_are_serialized_so_a_status_commit_cannot_split_a_replace(
    store: CatalogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    await store.upsert_transponders([make_transponder("t-1")], source="catalog-a")
    real_executemany = store.db.executemany
    inside_replace = asyncio.Event()
    release = asyncio.Event()

    async def paused_executemany(sql: str, params: object) -> object:
        result = await real_executemany(sql, params)  # type: ignore[arg-type]
        if "INSERT OR REPLACE INTO transponders" in sql:
            inside_replace.set()
            await release.wait()
        return result

    monkeypatch.setattr(store.db, "executemany", paused_executemany)
    replace = asyncio.create_task(
        store.upsert_transponders([make_transponder("t-2")], source="catalog-a")
    )
    await inside_replace.wait()
    status = asyncio.create_task(
        store.set_source_status(
            SourceStatus(
                name="other",
                last_ok=None,
                last_error=None,
                last_attempt=None,
                halted=False,
                message="",
            )
        )
    )
    # 50 ms is how long the blocked write is observed; lengthen it if a slow runner flakes.
    done, _ = await asyncio.wait({status}, timeout=0.05)
    assert not done
    release.set()
    await asyncio.gather(replace, status)
    assert [t.uuid for t in await store.transponders_for(25544)] == ["t-2"]


async def test_elements_round_trip_preserves_aware_datetimes(store: CatalogStore) -> None:
    original = make_elements()
    await store.upsert_elements([original], source="alpha")
    assert await store.latest_elements(25544) == original


async def test_all_latest_elements_returns_newest_per_satellite(store: CatalogStore) -> None:
    await store.upsert_elements(
        [
            make_elements(norad_id=1, source="alpha", epoch=T0),
            make_elements(norad_id=2, source="alpha", epoch=T0),
        ],
        source="alpha",
    )
    await store.upsert_elements(
        [make_elements(norad_id=1, source="beta", epoch=T0 + timedelta(hours=2))], source="beta"
    )
    latest = await store.all_latest_elements()
    assert set(latest) == {1, 2}
    assert latest[1].source == "beta"
    assert latest[2].source == "alpha"


async def test_all_latest_elements_empty(store: CatalogStore) -> None:
    assert await store.all_latest_elements() == {}


async def test_upsert_with_empty_list_is_noop(store: CatalogStore) -> None:
    assert await store.upsert_elements([], source="alpha") == 0
    assert await store.upsert_transponders([], source="catalog-a") == 0


async def test_known_satellites_survive_and_last_writer_wins(store: CatalogStore) -> None:
    await store.upsert_elements([make_elements(norad_id=7, name="OLD NAME")], source="alpha")
    await store.upsert_elements(
        [make_elements(norad_id=7, name="NEW NAME", source="beta")], source="beta"
    )
    await store.upsert_elements([make_elements(norad_id=3, name="THREE")], source="alpha")
    assert await store.known_satellites() == [(3, "THREE"), (7, "NEW NAME")]


async def test_transponders_for_returns_only_that_satellite(store: CatalogStore) -> None:
    await store.upsert_transponders(
        [
            make_transponder("t-1", norad_id=1),
            make_transponder("t-2", norad_id=2),
            make_transponder("t-3", norad_id=1),
        ],
        source="catalog-a",
    )
    found = await store.transponders_for(1)
    assert sorted(t.uuid for t in found) == ["t-1", "t-3"]
    assert await store.transponders_for(99) == []


async def test_upsert_transponders_replaces_same_uuid(store: CatalogStore) -> None:
    first = make_transponder("t-1", uplink_low_hz=1, uplink_high_hz=3)
    second = make_transponder("t-1", uplink_low_hz=5, uplink_high_hz=7)
    await store.upsert_transponders([first], source="catalog-a")
    await store.upsert_transponders([second], source="catalog-a")
    found = await store.transponders_for(25544)
    assert [t.uplink_low_hz for t in found] == [5]


async def test_upsert_transponders_removes_records_missing_from_the_fetch(
    store: CatalogStore,
) -> None:
    await store.upsert_transponders(
        [make_transponder("t-1"), make_transponder("t-2")], source="catalog-a"
    )
    assert await store.upsert_transponders([make_transponder("t-2")], source="catalog-a") == 1
    assert [t.uuid for t in await store.transponders_for(25544)] == ["t-2"]


async def test_upsert_transponders_leaves_other_sources_alone(store: CatalogStore) -> None:
    other = make_transponder("b-1").model_copy(update={"source": "catalog-b"})
    await store.upsert_transponders([other], source="catalog-b")
    await store.upsert_transponders([make_transponder("t-1")], source="catalog-a")
    await store.upsert_transponders([make_transponder("t-2")], source="catalog-a")
    assert sorted(t.uuid for t in await store.transponders_for(25544)) == ["b-1", "t-2"]


async def test_upsert_transponders_empty_fetch_removes_nothing(store: CatalogStore) -> None:
    await store.upsert_transponders([make_transponder("t-1")], source="catalog-a")
    assert await store.upsert_transponders([], source="catalog-a") == 0
    assert [t.uuid for t in await store.transponders_for(25544)] == ["t-1"]


async def test_upsert_transponders_rejects_record_from_another_source(
    store: CatalogStore,
) -> None:
    await store.upsert_transponders([make_transponder("t-1")], source="catalog-a")
    stray = make_transponder("b-1").model_copy(update={"source": "catalog-b"})
    with pytest.raises(ValueError, match=r"b-1.*catalog-b.*catalog-a"):
        await store.upsert_transponders([stray], source="catalog-a")
    assert [t.uuid for t in await store.transponders_for(25544)] == ["t-1"]


async def test_source_status_round_trip(store: CatalogStore) -> None:
    status = SourceStatus(
        name="alpha",
        last_ok=T0,
        last_attempt=T0 + timedelta(minutes=1),
        last_error="timeout",
        halted=True,
        message="backing off",
    )
    fresh = SourceStatus(
        name="beta", last_ok=None, last_attempt=None, last_error=None, halted=False, message=""
    )
    await store.set_source_status(status)
    await store.set_source_status(fresh)
    assert await store.source_statuses() == [status, fresh]
    await store.set_source_status(status.model_copy(update={"halted": False}))
    updated = await store.source_statuses()
    assert updated[0].halted is False


@pytest.mark.parametrize(
    ("low", "high", "expected"),
    [(100, 200, 150), (100, None, 100), (None, 200, 200), (None, None, None)],
)
def test_transponder_center_frequency(
    low: int | None, high: int | None, expected: int | None
) -> None:
    transponder = make_transponder(uplink_low_hz=low, uplink_high_hz=high)
    assert transponder.uplink_center_hz == expected


def test_transponder_downlink_center_uses_single_bound() -> None:
    assert make_transponder().downlink_center_hz == 435_800_000


async def test_all_transponders_groups_by_satellite_in_uuid_order(store: CatalogStore) -> None:
    await store.upsert_transponders(
        [
            make_transponder("t-3", norad_id=1),
            make_transponder("t-2", norad_id=2),
            make_transponder("t-1", norad_id=1),
        ],
        source="catalog-a",
    )
    grouped = await store.all_transponders()
    assert {norad_id: [t.uuid for t in found] for norad_id, found in grouped.items()} == {
        1: ["t-1", "t-3"],
        2: ["t-2"],
    }
    assert grouped[1] == await store.transponders_for(1)


async def test_all_transponders_empty(store: CatalogStore) -> None:
    assert await store.all_transponders() == {}
