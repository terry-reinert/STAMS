"""Persistent record of received telemetry frames."""

import json
from datetime import UTC
from typing import Any

import aiosqlite
from pydantic import AwareDatetime, BaseModel

from stams.telemetry.base import RawFrame

_COLUMNS = "id, pass_id, norad_id, source, received_at, raw, decoded_json"


class TelemetryRecord(BaseModel):
    """One stored telemetry frame.

    Attributes:
        id: Row id.
        pass_id: Pass being tracked when the frame arrived, if any.
        norad_id: Catalog number of that pass's satellite, if any.
        source: Name of the decoder that delivered the frame.
        received_at: When STAMS received the frame.
        raw_hex: The frame bytes as lowercase hex.
        length: Frame length in bytes.
        decoded: Reserved for in-process decoding; always None today.
    """

    id: int
    pass_id: int | None
    norad_id: int | None
    source: str
    received_at: AwareDatetime
    raw_hex: str
    length: int
    decoded: dict[str, Any] | None


def _record(row: aiosqlite.Row) -> TelemetryRecord:
    row_id, pass_id, norad_id, source, received_at, raw, decoded_json = row
    return TelemetryRecord(
        id=row_id,
        pass_id=pass_id,
        norad_id=norad_id,
        source=source,
        received_at=received_at,
        raw_hex=bytes(raw).hex(),
        length=len(raw),
        decoded=json.loads(decoded_json) if decoded_json else None,
    )


class TelemetryStore:
    """Reads and writes telemetry frames on an open database connection."""

    def __init__(self, db: aiosqlite.Connection) -> None:
        """Wrap a connection returned by ``stams.db.open_db``."""
        self._db = db

    async def add(
        self, frame: RawFrame, *, source: str, pass_id: int | None, norad_id: int | None
    ) -> TelemetryRecord:
        """Store one frame.

        Args:
            frame: The frame as delivered by the decoder.
            source: Name of the decoder that delivered it.
            pass_id: Pass being tracked at the time, if any; it must exist.
            norad_id: Catalog number of that pass's satellite, if any.

        Returns:
            The stored record.

        Raises:
            aiosqlite.IntegrityError: ``pass_id`` names no pass.
        """
        cursor = await self._db.execute(
            "INSERT INTO telemetry (pass_id, norad_id, source, received_at, raw) "
            "VALUES (?, ?, ?, ?, ?)",
            (pass_id, norad_id, source, frame.received_at.astimezone(UTC).isoformat(), frame.raw),
        )
        await self._db.commit()
        if cursor.lastrowid is None:
            raise RuntimeError(f"telemetry frame from {source} was not inserted")
        return TelemetryRecord(
            id=cursor.lastrowid,
            pass_id=pass_id,
            norad_id=norad_id,
            source=source,
            received_at=frame.received_at.astimezone(UTC),
            raw_hex=frame.raw.hex(),
            length=len(frame.raw),
            decoded=None,
        )

    async def recent(self, limit: int = 50, *, pass_id: int | None = None) -> list[TelemetryRecord]:
        """Return up to ``limit`` frames, newest first.

        Args:
            limit: Most frames to return.
            pass_id: Return only this pass's frames when given.
        """
        query = f"SELECT {_COLUMNS} FROM telemetry"
        params: tuple[int, ...] = (limit,)
        if pass_id is not None:
            query += " WHERE pass_id = ?"
            params = (pass_id, limit)
        async with self._db.execute(f"{query} ORDER BY id DESC LIMIT ?", params) as cursor:
            rows = await cursor.fetchall()
        return [_record(row) for row in rows]
