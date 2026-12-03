"""Persistence for element sets, transponders, and source status."""

from datetime import UTC, datetime

import aiosqlite

from stams.catalog.models import ElementSet, SourceStatus, Transponder

_TIME_FORMAT = "%Y-%m-%dT%H:%M:%S.%f+00:00"

_LATEST_ELEMENTS_ALL = """
    SELECT omm_json FROM (
        SELECT omm_json, ROW_NUMBER() OVER (
            PARTITION BY norad_id ORDER BY epoch DESC, fetched_at DESC
        ) AS rank FROM elements
    ) WHERE rank = 1
"""


def _encode_time(value: datetime | None) -> str | None:
    """Format a UTC-aware time as fixed-width text so string order is time order."""
    return None if value is None else value.astimezone(UTC).strftime(_TIME_FORMAT)


def _decode_time(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


class CatalogStore:
    """Reads and writes catalog data on an open database connection."""

    def __init__(self, db: aiosqlite.Connection) -> None:
        """Wrap a connection returned by ``stams.db.open_db``."""
        self.db = db

    async def upsert_elements(self, records: list[ElementSet]) -> int:
        """Insert or replace element sets keyed by satellite and source.

        Also records each satellite's name, so names persist if a source drops it.

        Args:
            records: Element sets to store.

        Returns:
            Number of records written.
        """
        for record in records:
            await self.db.execute(
                "INSERT OR REPLACE INTO elements "
                "(norad_id, source, epoch, fetched_at, omm_json) VALUES (?, ?, ?, ?, ?)",
                (
                    record.norad_id,
                    record.source,
                    _encode_time(record.epoch),
                    _encode_time(record.fetched_at),
                    record.model_dump_json(),
                ),
            )
            await self.db.execute(
                "INSERT OR REPLACE INTO satellite_names (norad_id, name, source) VALUES (?, ?, ?)",
                (record.norad_id, record.object_name, record.source),
            )
        await self.db.commit()
        return len(records)

    async def latest_elements(self, norad_id: int) -> ElementSet | None:
        """Return the newest-epoch element set across sources, newest fetch breaking ties."""
        async with self.db.execute(
            "SELECT omm_json FROM elements WHERE norad_id = ? "
            "ORDER BY epoch DESC, fetched_at DESC LIMIT 1",
            (norad_id,),
        ) as cursor:
            row = await cursor.fetchone()
        return None if row is None else ElementSet.model_validate_json(row[0])

    async def all_latest_elements(self) -> dict[int, ElementSet]:
        """Return the newest element set for every satellite, keyed by catalog number."""
        async with self.db.execute(_LATEST_ELEMENTS_ALL) as cursor:
            rows = await cursor.fetchall()
        parsed = [ElementSet.model_validate_json(row[0]) for row in rows]
        return {element.norad_id: element for element in parsed}

    async def upsert_transponders(self, records: list[Transponder], *, source: str) -> int:
        """Replace one source's transponder records with ``records`` in one transaction.

        Records are inserted or replaced by UUID, then every stored record of ``source``
        whose UUID is not in ``records`` is deleted. Other sources' records are untouched.

        Args:
            records: The source's complete current set of transponders.
            source: Name of the source that produced ``records``.

        Returns:
            Number of records written.

        Raises:
            ValueError: A record belongs to a different source; nothing is written.
        """
        for record in records:
            if record.source != source:
                msg = f"transponder {record.uuid} is from {record.source!r}, not {source!r}"
                raise ValueError(msg)
        fetched_at = _encode_time(datetime.now(UTC))
        rows = [(r.uuid, r.norad_id, r.source, r.model_dump_json(), fetched_at) for r in records]
        async with self.db.execute(
            "SELECT uuid FROM transponders WHERE source = ?", (source,)
        ) as cursor:
            stored = {row[0] for row in await cursor.fetchall()}
        stale = [(uuid,) for uuid in stored - {r.uuid for r in records}]
        try:
            await self.db.executemany(
                "INSERT OR REPLACE INTO transponders "
                "(uuid, norad_id, source, record_json, fetched_at) VALUES (?, ?, ?, ?, ?)",
                rows,
            )
            await self.db.executemany("DELETE FROM transponders WHERE uuid = ?", stale)
        except BaseException:
            await self.db.rollback()
            raise
        await self.db.commit()
        return len(records)

    async def transponders_for(self, norad_id: int) -> list[Transponder]:
        """Return every stored transponder for one satellite."""
        async with self.db.execute(
            "SELECT record_json FROM transponders WHERE norad_id = ? ORDER BY uuid",
            (norad_id,),
        ) as cursor:
            rows = await cursor.fetchall()
        return [Transponder.model_validate_json(row[0]) for row in rows]

    async def all_transponders(self) -> dict[int, list[Transponder]]:
        """Return every stored transponder grouped by catalog number, each group by UUID."""
        async with self.db.execute("SELECT record_json FROM transponders ORDER BY uuid") as cursor:
            rows = await cursor.fetchall()
        grouped: dict[int, list[Transponder]] = {}
        for row in rows:
            record = Transponder.model_validate_json(row[0])
            grouped.setdefault(record.norad_id, []).append(record)
        return grouped

    async def set_source_status(self, status: SourceStatus) -> None:
        """Insert or replace the status row for one source."""
        await self.db.execute(
            "INSERT OR REPLACE INTO source_status "
            "(name, last_ok, last_error, last_attempt, halted, message) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                status.name,
                _encode_time(status.last_ok),
                status.last_error,
                _encode_time(status.last_attempt),
                int(status.halted),
                status.message,
            ),
        )
        await self.db.commit()

    async def source_statuses(self) -> list[SourceStatus]:
        """Return the status of every known source, ordered by name."""
        async with self.db.execute(
            "SELECT name, last_ok, last_error, last_attempt, halted, message "
            "FROM source_status ORDER BY name"
        ) as cursor:
            rows = await cursor.fetchall()
        return [
            SourceStatus(
                name=name,
                last_ok=_decode_time(last_ok),
                last_error=last_error,
                last_attempt=_decode_time(last_attempt),
                halted=bool(halted),
                message=message,
            )
            for name, last_ok, last_error, last_attempt, halted, message in rows
        ]

    async def known_satellites(self) -> list[tuple[int, str]]:
        """Return ``(norad_id, name)`` for every satellite ever stored, by catalog number."""
        async with self.db.execute(
            "SELECT norad_id, name FROM satellite_names ORDER BY norad_id"
        ) as cursor:
            rows = await cursor.fetchall()
        return [(row[0], row[1]) for row in rows]
