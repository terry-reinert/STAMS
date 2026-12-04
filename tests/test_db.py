"""Tests for the SQLite connection and schema."""

from pathlib import Path

import aiosqlite

from stams.db import open_db

EXPECTED_TABLES = {
    "elements",
    "transponders",
    "source_status",
    "satellite_names",
    "passes",
    "telemetry",
    "events",
}


async def _table_names(db) -> set[str]:
    async with db.execute("SELECT name FROM sqlite_master WHERE type='table'") as cur:
        return {row[0] for row in await cur.fetchall()}


async def test_open_db_creates_schema_idempotently(tmp_path: Path) -> None:
    path = tmp_path / "stams.db"
    first = await open_db(path)
    await first.close()
    second = await open_db(path)
    try:
        assert await _table_names(second) >= EXPECTED_TABLES
    finally:
        await second.close()


async def test_open_db_sets_wal_and_foreign_keys(tmp_path: Path) -> None:
    db = await open_db(tmp_path / "stams.db")
    try:
        async with db.execute("PRAGMA journal_mode") as cur:
            row = await cur.fetchone()
            assert row is not None
            assert row[0] == "wal"
        async with db.execute("PRAGMA foreign_keys") as cur:
            row = await cur.fetchone()
            assert row is not None
            assert row[0] == 1
    finally:
        await db.close()


LEGACY_TELEMETRY = """CREATE TABLE telemetry (
    id INTEGER PRIMARY KEY,
    pass_id INTEGER REFERENCES passes(id),
    norad_id INTEGER NOT NULL,
    source TEXT NOT NULL,
    received_at TEXT NOT NULL,
    raw BLOB,
    decoded_json TEXT
)"""


async def _telemetry_columns(db) -> dict[str, int]:
    async with db.execute("PRAGMA table_info(telemetry)") as cur:
        return {row[1]: row[3] for row in await cur.fetchall()}


async def test_legacy_telemetry_table_is_rebuilt(tmp_path: Path) -> None:
    path = tmp_path / "stams.db"
    legacy = await aiosqlite.connect(path)
    await legacy.execute(LEGACY_TELEMETRY)
    await legacy.commit()
    await legacy.close()
    db = await open_db(path)
    try:
        columns = await _telemetry_columns(db)
        assert columns["norad_id"] == 0
        assert columns["raw"] == 1
        async with db.execute("PRAGMA index_list(telemetry)") as cur:
            assert any(row[1] == "telemetry_pass_id" for row in await cur.fetchall())
    finally:
        await db.close()


async def test_open_db_twice_keeps_telemetry_rows(tmp_path: Path) -> None:
    path = tmp_path / "stams.db"
    first = await open_db(path)
    await first.execute(
        "INSERT INTO telemetry (source, received_at, raw) "
        "VALUES ('d', '2026-12-04T00:00:00Z', x'00')"
    )
    await first.commit()
    await first.close()
    second = await open_db(path)
    try:
        async with second.execute("SELECT source FROM telemetry") as cur:
            assert [row[0] for row in await cur.fetchall()] == ["d"]
    finally:
        await second.close()
