"""Tests for the telemetry store."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import aiosqlite
import pytest

from stams.db import open_db
from stams.telemetry.base import RawFrame
from stams.telemetry.store import TelemetryStore

NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[aiosqlite.Connection]:
    connection = await open_db(tmp_path / "stams.db")
    try:
        yield connection
    finally:
        await connection.close()


async def _pass_id(db: aiosqlite.Connection) -> int:
    cursor = await db.execute(
        "INSERT INTO passes (norad_id, name, aos, los) VALUES (25544, 'ISS', 'a', 'b')"
    )
    await db.commit()
    assert cursor.lastrowid is not None
    return cursor.lastrowid


async def test_add_and_recent_newest_first(db):
    store = TelemetryStore(db)
    first = await store.add(
        RawFrame(received_at=NOW, raw=b"\x01"), source="d", pass_id=None, norad_id=None
    )
    later = RawFrame(received_at=NOW + timedelta(seconds=1), raw=b"\x02")
    second = await store.add(later, source="d", pass_id=None, norad_id=None)
    records = await store.recent()
    assert [r.id for r in records] == [second.id, first.id]
    assert records[0].received_at == NOW + timedelta(seconds=1)
    assert records[0].decoded is None


async def test_added_record_reports_received_at_in_utc_like_recent(db):
    store = TelemetryStore(db)
    local = NOW.astimezone(timezone(timedelta(hours=9)))
    added = await store.add(
        RawFrame(received_at=local, raw=b"\x01"), source="d", pass_id=None, norad_id=None
    )
    (stored,) = await store.recent()
    assert added.received_at.isoformat() == stored.received_at.isoformat()
    assert added.received_at.utcoffset() == timedelta(0)


async def test_recent_honours_limit(db):
    store = TelemetryStore(db)
    for value in range(3):
        frame = RawFrame(received_at=NOW, raw=bytes([value]))
        await store.add(frame, source="d", pass_id=None, norad_id=None)
    assert len(await store.recent(limit=2)) == 2


async def test_recent_filters_by_pass(db):
    store = TelemetryStore(db)
    pass_id = await _pass_id(db)
    kept = await store.add(
        RawFrame(received_at=NOW, raw=b"\x01"), source="d", pass_id=pass_id, norad_id=25544
    )
    await store.add(RawFrame(received_at=NOW, raw=b"\x02"), source="d", pass_id=None, norad_id=None)
    records = await store.recent(pass_id=pass_id)
    assert [r.id for r in records] == [kept.id]
    assert records[0].pass_id == pass_id
    assert records[0].norad_id == 25544


async def test_frame_without_pass_stores_nulls(db):
    store = TelemetryStore(db)
    record = await store.add(
        RawFrame(received_at=NOW, raw=b"\x01"), source="d", pass_id=None, norad_id=None
    )
    assert record.pass_id is None
    assert record.norad_id is None
    assert (await store.recent())[0] == record


async def test_raw_round_trips_as_hex(db):
    store = TelemetryStore(db)
    record = await store.add(
        RawFrame(received_at=NOW, raw=b"\x00\xc0\xff"), source="d", pass_id=None, norad_id=None
    )
    assert record.raw_hex == "00c0ff"
    assert record.length == 3
    assert (await store.recent())[0].raw_hex == "00c0ff"


async def test_foreign_key_requires_an_existing_pass(db):
    store = TelemetryStore(db)
    with pytest.raises(aiosqlite.IntegrityError):
        await store.add(
            RawFrame(received_at=NOW, raw=b"\x01"), source="d", pass_id=999, norad_id=None
        )
