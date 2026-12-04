"""Persistent record of tracked passes and how each one ended."""

import json
from datetime import UTC, datetime

import aiosqlite
from pydantic import AwareDatetime, BaseModel

from stams.predict.passes import Pass

_COLUMNS = (
    "id",
    "norad_id",
    "name",
    "transponder_uuid",
    "devices_json",
    "aos",
    "los",
    "max_elevation_deg",
    "outcome",
    "outcome_reason",
    "command_count",
    "retune_count",
    "frames",
)
_FRAME_COUNT = "(SELECT COUNT(*) FROM telemetry WHERE telemetry.pass_id = passes.id) AS frames"
_SELECT_RECENT = (
    f"SELECT {', '.join(c for c in _COLUMNS if c != 'frames')}, {_FRAME_COUNT} "
    "FROM passes ORDER BY id DESC LIMIT ?"
)


class PassRecord(BaseModel):
    """One tracked pass.

    Attributes:
        id: Row id, assigned when the track starts.
        norad_id: Catalog number of the satellite.
        name: Satellite name.
        transponder_uuid: Transponder tuned during the pass, if any.
        devices: Device name per role used for the pass; followers appear as
            ``follower:<name>``.
        aos: Predicted acquisition of signal.
        los: Predicted loss of signal.
        max_elevation_deg: Predicted peak elevation.
        outcome: ``completed``, ``aborted``, or ``skipped``; None while the track runs.
            A track stopped while parking is ``completed``.
        outcome_reason: Why the track ended, such as ``parked`` or ``park cut short:
            preempted by operator``; None while it runs.
        command_count: Rotator commands sent; None while the track runs.
        retune_count: Radio retunes sent; None while the track runs or when the pass
            tuned no radios.
        frames: Telemetry frames stored for the pass.
    """

    id: int
    norad_id: int
    name: str
    transponder_uuid: str | None
    devices: dict[str, str]
    aos: AwareDatetime
    los: AwareDatetime
    max_elevation_deg: float
    outcome: str | None
    outcome_reason: str | None
    command_count: int | None
    retune_count: int | None
    frames: int


def _encode_time(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _record(row: aiosqlite.Row) -> PassRecord:
    values = dict(zip(_COLUMNS, row, strict=True))
    values["devices"] = json.loads(values.pop("devices_json") or "{}")
    return PassRecord.model_validate(values)


class PassHistory:
    """Reads and writes pass records on an open database connection."""

    def __init__(self, db: aiosqlite.Connection) -> None:
        """Wrap a connection returned by ``stams.db.open_db``."""
        self._db = db

    async def start(self, p: Pass, devices: dict[str, str], *, transponder_uuid: str | None) -> int:
        """Record that tracking of a pass has started.

        Args:
            p: The pass being tracked.
            devices: Device name per role used for the pass.
            transponder_uuid: Transponder tuned during the pass, if any.

        Returns:
            The new record's id.
        """
        cursor = await self._db.execute(
            "INSERT INTO passes (norad_id, name, transponder_uuid, devices_json, aos, los, "
            "max_elevation_deg) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                p.norad_id,
                p.name,
                transponder_uuid,
                json.dumps(devices),
                _encode_time(p.aos),
                _encode_time(p.los),
                p.max_elevation_deg,
            ),
        )
        await self._db.commit()
        if cursor.lastrowid is None:
            raise RuntimeError(f"pass record for {p.norad_id} at {p.aos} was not inserted")
        return cursor.lastrowid

    async def skip(self, p: Pass, reason: str) -> int:
        """Record a pass the scheduler decided not to run.

        Args:
            p: The pass that was skipped.
            reason: Why it was skipped.

        Returns:
            The new record's id.
        """
        cursor = await self._db.execute(
            "INSERT INTO passes (norad_id, name, transponder_uuid, devices_json, aos, los, "
            "max_elevation_deg, outcome, outcome_reason, command_count, retune_count) "
            "VALUES (?, ?, NULL, '{}', ?, ?, ?, 'skipped', ?, 0, 0)",
            (
                p.norad_id,
                p.name,
                _encode_time(p.aos),
                _encode_time(p.los),
                p.max_elevation_deg,
                reason,
            ),
        )
        await self._db.commit()
        if cursor.lastrowid is None:
            raise RuntimeError(f"skip record for {p.norad_id} at {p.aos} was not inserted")
        return cursor.lastrowid

    async def finish(
        self,
        pass_id: int,
        outcome: str,
        reason: str | None,
        command_count: int,
        *,
        retune_count: int | None,
    ) -> None:
        """Record how a tracked pass ended.

        Args:
            pass_id: Id returned by ``start``.
            outcome: ``completed`` or ``aborted``.
            reason: Why the track ended.
            command_count: Rotator commands sent during the pass.
            retune_count: Radio retunes sent during the pass, None when it tuned no radios.

        Raises:
            KeyError: No record has that id.
        """
        cursor = await self._db.execute(
            "UPDATE passes SET outcome = ?, outcome_reason = ?, command_count = ?, "
            "retune_count = ? WHERE id = ?",
            (outcome, reason, command_count, retune_count, pass_id),
        )
        await self._db.commit()
        if cursor.rowcount == 0:
            raise KeyError(f"no pass record {pass_id}")

    async def close_open(self, reason: str) -> int:
        """Mark every record still without an outcome as aborted.

        Args:
            reason: Recorded as why each of those tracks ended.

        Returns:
            How many records were closed.
        """
        cursor = await self._db.execute(
            "UPDATE passes SET outcome = 'aborted', outcome_reason = ? WHERE outcome IS NULL",
            (reason,),
        )
        await self._db.commit()
        return cursor.rowcount

    async def recent(self, limit: int = 50) -> list[PassRecord]:
        """Return up to ``limit`` records, the most recently started first."""
        async with self._db.execute(_SELECT_RECENT, (limit,)) as cursor:
            rows = await cursor.fetchall()
        return [_record(row) for row in rows]
