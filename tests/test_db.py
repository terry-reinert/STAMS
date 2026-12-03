"""Tests for the SQLite connection and schema."""

from pathlib import Path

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
