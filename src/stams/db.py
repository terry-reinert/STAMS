"""SQLite connection setup and schema."""

from pathlib import Path

import aiosqlite

SCHEMA: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS elements (
        norad_id INTEGER NOT NULL,
        source TEXT NOT NULL,
        epoch TEXT NOT NULL,
        fetched_at TEXT NOT NULL,
        omm_json TEXT NOT NULL,
        PRIMARY KEY (norad_id, source)
    )""",
    "CREATE INDEX IF NOT EXISTS elements_norad_id ON elements (norad_id)",
    """CREATE TABLE IF NOT EXISTS transponders (
        uuid TEXT PRIMARY KEY,
        norad_id INTEGER NOT NULL,
        source TEXT NOT NULL,
        record_json TEXT NOT NULL,
        fetched_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS transponders_norad_id ON transponders (norad_id)",
    """CREATE TABLE IF NOT EXISTS source_status (
        name TEXT PRIMARY KEY,
        last_ok TEXT,
        last_error TEXT,
        last_attempt TEXT,
        halted INTEGER NOT NULL,
        message TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS satellite_names (
        norad_id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        source TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS passes (
        id INTEGER PRIMARY KEY,
        norad_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        transponder_uuid TEXT,
        devices_json TEXT,
        aos TEXT NOT NULL,
        los TEXT NOT NULL,
        max_elevation_deg REAL,
        outcome TEXT,
        outcome_reason TEXT,
        command_count INTEGER,
        retune_count INTEGER
    )""",
    """CREATE TABLE IF NOT EXISTS telemetry (
        id INTEGER PRIMARY KEY,
        pass_id INTEGER REFERENCES passes(id),
        norad_id INTEGER NOT NULL,
        source TEXT NOT NULL,
        received_at TEXT NOT NULL,
        raw BLOB,
        decoded_json TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS telemetry_pass_id ON telemetry (pass_id)",
    """CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY,
        at TEXT NOT NULL,
        level TEXT NOT NULL,
        kind TEXT NOT NULL,
        message TEXT NOT NULL,
        data_json TEXT
    )""",
)


async def open_db(path: Path) -> aiosqlite.Connection:
    """Open the database, enable WAL and foreign keys, and create missing tables.

    Args:
        path: Location of the SQLite file; it is created if absent.

    Returns:
        An open connection the caller must close.
    """
    db = await aiosqlite.connect(path)
    try:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("PRAGMA foreign_keys=ON")
        for statement in SCHEMA:
            await db.execute(statement)
        await db.commit()
    except BaseException:
        await db.close()
        raise
    return db
