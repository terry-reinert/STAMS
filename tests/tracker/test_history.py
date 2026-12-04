"""Tests for pass history."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import aiosqlite
import pytest

from stams.db import open_db
from stams.predict.passes import Pass
from stams.telemetry.base import RawFrame
from stams.telemetry.store import TelemetryStore
from stams.tracker.history import PassHistory

AOS = datetime(2026, 12, 1, 19, 51, 53, 500_000, tzinfo=UTC)


def make_pass(norad_id: int = 25544, aos: datetime = AOS) -> Pass:
    return Pass(
        norad_id=norad_id,
        name="ISS (ZARYA)",
        aos=aos,
        aos_azimuth_deg=182.7,
        max_time=aos + timedelta(minutes=4),
        max_elevation_deg=11.0,
        max_azimuth_deg=130.0,
        los=aos + timedelta(minutes=9),
        los_azimuth_deg=73.8,
        duration_s=540.0,
        stale=False,
        trackable=True,
        transponder_uuid="tx-1",
    )


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[aiosqlite.Connection]:
    connection = await open_db(tmp_path / "stams.db")
    try:
        yield connection
    finally:
        await connection.close()


async def test_history_start_finish_and_recent(db):
    history = PassHistory(db)
    first = await history.start(make_pass(), {"rotator": "g5500"}, transponder_uuid="tx-1")
    later = make_pass(norad_id=7530, aos=AOS + timedelta(hours=2))
    second = await history.start(later, {}, transponder_uuid=None)
    await history.finish(first, "completed", "parked", 42, retune_count=None)

    records = await history.recent()

    assert [r.id for r in records] == [second, first]
    done = records[1]
    assert done.norad_id == 25544
    assert done.name == "ISS (ZARYA)"
    assert done.transponder_uuid == "tx-1"
    assert done.devices == {"rotator": "g5500"}
    assert done.aos == AOS
    assert done.los == AOS + timedelta(minutes=9)
    assert done.max_elevation_deg == 11.0
    assert (done.outcome, done.outcome_reason, done.command_count) == ("completed", "parked", 42)
    assert done.retune_count is None
    open_record = records[0]
    assert open_record.transponder_uuid is None
    assert open_record.devices == {}
    assert open_record.outcome is None
    assert open_record.outcome_reason is None
    assert open_record.command_count is None
    assert open_record.retune_count is None


async def test_history_records_the_tuned_transponder_devices_and_retunes(db):
    history = PassHistory(db)
    devices = {"rotator": "g5500", "uplink": "rig", "downlink": "rig", "follower:sdr": "sdr"}
    pass_id = await history.start(make_pass(), devices, transponder_uuid="fm-2")
    await history.finish(pass_id, "aborted", "stopped by operator", 5, retune_count=17)

    record = (await history.recent())[0]

    assert record.transponder_uuid == "fm-2"
    assert record.devices == devices
    assert (record.outcome, record.command_count, record.retune_count) == ("aborted", 5, 17)


async def test_recent_honours_limit(db):
    history = PassHistory(db)
    ids = [
        await history.start(make_pass(aos=AOS + timedelta(hours=h)), {}, transponder_uuid=None)
        for h in range(3)
    ]
    assert [r.id for r in await history.recent(limit=2)] == ids[:0:-1]


async def test_recent_on_empty_history_is_empty(db):
    assert await PassHistory(db).recent() == []


async def test_finish_unknown_pass_raises(db):
    with pytest.raises(KeyError, match="no pass record 99"):
        await PassHistory(db).finish(99, "aborted", "gone", 0, retune_count=None)


async def test_history_survives_reopening(tmp_path: Path):
    path = tmp_path / "stams.db"
    connection = await open_db(path)
    pass_id = await PassHistory(connection).start(
        make_pass(), {"rotator": "g5500"}, transponder_uuid="tx-1"
    )
    await connection.close()
    connection = await open_db(path)
    try:
        records = await PassHistory(connection).recent()
    finally:
        await connection.close()
    assert [r.id for r in records] == [pass_id]


async def test_close_open_aborts_only_unfinished_records(db):
    history = PassHistory(db)
    done = await history.start(make_pass(), {}, transponder_uuid=None)
    open_id = await history.start(
        make_pass(norad_id=7530), {"rotator": "g5500"}, transponder_uuid=None
    )
    await history.finish(done, "completed", "parked", 3, retune_count=None)

    assert await history.close_open("service restarted") == 1
    assert await history.close_open("service restarted") == 0

    records = {r.id: r for r in await history.recent()}
    assert (records[open_id].outcome, records[open_id].outcome_reason) == (
        "aborted",
        "service restarted",
    )
    assert (records[done].outcome, records[done].outcome_reason) == ("completed", "parked")
    assert records[done].command_count == 3


async def test_skip_records_a_skipped_row(db):
    history = PassHistory(db)
    row_id = await history.skip(make_pass(), "overlaps ISS (priority 2 > 0)")
    (record,) = await history.recent()
    assert record.id == row_id
    assert (record.outcome, record.outcome_reason) == ("skipped", "overlaps ISS (priority 2 > 0)")
    assert (record.devices, record.transponder_uuid, record.command_count) == ({}, None, 0)


async def test_recent_counts_each_pass_frames(db):
    history = PassHistory(db)
    store = TelemetryStore(db)
    with_frames = await history.start(make_pass(), {}, transponder_uuid=None)
    without = await history.start(
        make_pass(norad_id=7530, aos=AOS + timedelta(hours=2)), {}, transponder_uuid=None
    )
    for payload in (b"\x01", b"\x02"):
        frame = RawFrame(received_at=AOS, raw=payload)
        await store.add(frame, source="d", pass_id=with_frames, norad_id=25544)
    await store.add(RawFrame(received_at=AOS, raw=b"\x03"), source="d", pass_id=None, norad_id=None)
    counts = {record.id: record.frames for record in await history.recent()}
    assert counts == {with_frames: 2, without: 0}
