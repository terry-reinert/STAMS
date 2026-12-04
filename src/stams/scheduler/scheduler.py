"""The scheduler loop: predicts passes, decides which to track, and starts them unattended.

Each tick the scheduler predicts the passes of every enabled satellite when its
predictions are marked dirty or are half an hour old, resolves the schedule table, and
starts the pass that is due. Every row of the table has one status:

- ``candidate``: predicted, but not to be tracked: not enabled, auto off, below the
  satellite's minimum elevation, or not trackable.
- ``queued``: to be tracked unattended.
- ``forced``: to be tracked because the operator forced it, even with auto off.
- ``skipped``: not to be tracked: it lost an overlap, its start failed, or a manual track
  held the station until its LOS. A skipped pass is written to the pass history once,
  when its AOS arrives, or at once when its start failed.
- ``running``: the tracker is running it.
- ``done``: it was started once and has ended.

A queued or forced pass is due from its lead time before AOS until its LOS, and starts
when the tracker is free. A forced pass stops an automatic track to start, unless that
track is a forced pass too; a queued pass waits for one to finish. A manual track is
never stopped: a pass waits for it, and is skipped if it is still waiting at its LOS.
"""

import asyncio
import contextlib
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Protocol

from stams.api.events import EventHub
from stams.catalog.catalog import Catalog
from stams.catalog.models import Satellite
from stams.config import Settings
from stams.drivers.errors import CommandRejected
from stams.predict import passes as predict_passes
from stams.predict.observer import LocationUnset, Observer
from stams.predict.passes import Pass
from stams.scheduler.schedule import (
    PassKey,
    ResolveInput,
    ScheduledPass,
    ScheduleStatus,
    overlaps,
    pass_key,
    resolve,
)
from stams.tracker.history import PassHistory
from stams.tracker.status import ACTIVE_STATES, TrackBusy, TrackOrigin, TrackStatus

_LOG = logging.getLogger("stams.scheduler")

REPREDICT_SECONDS = 1800.0
KEY_TOLERANCE = timedelta(seconds=1)
MANUAL_HOLD_REASON = "manual track in progress"
PASS_OVER_REASON = "pass over"
_CONTENDERS = frozenset({ScheduleStatus.FORCED, ScheduleStatus.QUEUED})
_STARTED = frozenset({ScheduleStatus.RUNNING, ScheduleStatus.DONE})


class TrackerLike(Protocol):
    """The part of the tracker the scheduler drives."""

    @property
    def status(self) -> TrackStatus:
        """What the tracker is doing now."""
        ...

    async def start(
        self,
        satellite: Satellite,
        p: Pass,
        *,
        transponder_uuid: str | None = None,
        origin: TrackOrigin = TrackOrigin.MANUAL,
    ) -> TrackStatus:
        """Start tracking a pass."""
        ...

    async def stop(self, reason: str = ...) -> None:
        """Stop the running track."""
        ...


class ScheduleRejected(ValueError):  # noqa: N818 - names the outcome, like CommandRejected
    """Raised when a pass cannot be forced: not trackable, or already started."""


class PassNotInTable(ScheduleRejected):
    """Raised when the (norad_id, aos) pair matches no row of the table."""


def _near[P: Pass](rows: Iterable[P], norad_id: int, aos: datetime) -> P | None:
    """The first row of a satellite whose AOS is within one second of ``aos``."""
    return next(
        (r for r in rows if r.norad_id == norad_id and abs(r.aos - aos) <= KEY_TOLERANCE), None
    )


def _moves(old: Iterable[Pass], fresh: Sequence[Pass]) -> dict[PassKey, PassKey]:
    """Map each old pass to the fresh pass of the same satellite that overlaps it in time."""
    by_satellite: dict[int, list[Pass]] = defaultdict(list)
    for p in fresh:
        by_satellite[p.norad_id].append(p)
    moves = {}
    for before in old:
        after = next(
            (p for p in by_satellite[before.norad_id] if overlaps(before, p, timedelta(0))), None
        )
        if after is not None:
            moves[pass_key(before)] = pass_key(after)
    return moves


def _plain(row: ScheduledPass) -> Pass:
    return Pass.model_validate(row.model_dump(include=set(Pass.model_fields)))


def _start_failure(err: Exception) -> str:
    if isinstance(err, KeyError) and err.args:
        return str(err.args[0])
    return str(err)


class Scheduler:
    """Keeps the schedule table and starts due passes on the tracker."""

    def __init__(  # noqa: PLR0913 - keyword-only dependencies of the composition root
        self,
        *,
        catalog: Catalog,
        observer: Callable[[], Observer | None],
        tracker: Callable[[], TrackerLike],
        history: PassHistory,
        events: EventHub,
        settings: Callable[[], Settings],
        lock: asyncio.Lock,
        now: Callable[[], datetime],
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """Create a scheduler with an empty table; the first tick predicts.

        Args:
            catalog: Enabled satellites and their settings.
            observer: Returns the station observer, or None while the location is unset.
            tracker: Returns the current tracker.
            history: Pass history where skipped passes are recorded.
            events: Hub receiving ``schedule.updated`` events.
            settings: Returns the current settings.
            lock: Held while deciding to start or stop a track.
            now: Current UTC time.
            sleep: Waits between ticks of ``run``.
        """
        self._catalog = catalog
        self._observer = observer
        self._tracker = tracker
        self._history = history
        self._events = events
        self._settings = settings
        self._lock = lock
        self._now = now
        self._sleep = sleep
        self._passes: list[Pass] = []
        self._satellites: dict[int, Satellite] = {}
        self._table: list[ScheduledPass] = []
        self._forced: set[PassKey] = set()
        self._finished: set[PassKey] = set()
        self._failed: dict[PassKey, str] = {}
        self._lost: dict[PassKey, str] = {}
        self._recorded: set[PassKey] = set()
        self._held: dict[PassKey, ScheduledPass] = {}
        self._started: dict[int, PassKey] = {}
        self._seen: TrackStatus | None = None
        self._dirty: str | None = None
        self._last_predicted: datetime | None = None
        self._published: list[tuple[PassKey, ScheduleStatus, str | None]] | None = None
        self._task: asyncio.Task[None] | None = None
        self._stopping = False

    @property
    def table(self) -> list[ScheduledPass]:
        """The last resolved table, sorted by AOS and then catalog number."""
        return list(self._table)

    @property
    def next_pass(self) -> ScheduledPass | None:
        """The first queued or forced pass whose AOS is still ahead."""
        now = self._now()
        return next((r for r in self._table if r.status in _CONTENDERS and r.aos > now), None)

    def invalidate(self, reason: str) -> None:
        """Mark the predictions dirty so the next tick predicts again.

        Args:
            reason: Published as the reason of the update that prediction causes.
        """
        self._dirty = reason

    async def force(self, norad_id: int, aos: datetime, forced: bool) -> ScheduledPass:
        """Force a pass to be tracked, or withdraw that.

        Args:
            norad_id: Catalog number of the pass's satellite.
            aos: AOS of the pass, matched within one second.
            forced: True to force the pass, False to withdraw the force.

        Returns:
            The pass's row after resolving the table again.

        Raises:
            PassNotInTable: No row matches the satellite and AOS.
            ScheduleRejected: Forcing a pass that is not trackable, already started, over,
                or skipped for good after losing an overlap.

        Forcing a pass whose start failed, or that waited out a manual track, clears that
        skip so the pass is tried again; a later failure is recorded again.
        """
        row = _near(self._table, norad_id, aos)
        if row is None:
            raise PassNotInTable("no such pass")
        key = pass_key(row)
        if forced:
            if not row.trackable:
                raise ScheduleRejected("pass is not trackable")
            if row.status in _STARTED:
                raise ScheduleRejected("pass already started")
            if row.los <= self._now():
                raise ScheduleRejected(PASS_OVER_REASON)
            if key in self._lost:
                raise ScheduleRejected("pass already skipped")
            if self._failed.pop(key, None) is not None:
                self._recorded.discard(key)
            self._forced.add(key)
        else:
            self._forced.discard(key)
        self._refresh("forced" if forced else "unforced")
        return next(r for r in self._table if pass_key(r) == key)

    async def tick(self) -> None:
        """Predict if due, resolve the table, record skips, and start the due pass."""
        now = self._now()
        predicted = await self._maybe_predict(now)
        self._observe_tracker(self._tracker().status)
        self._resolve()
        self._publish_if_changed(predicted or "tracker")
        await self._record_skips(now)
        await self._expire_held(now)
        due = self._due(now)
        if due is not None:
            await self._dispatch(due)

    async def run(self) -> None:
        """Tick once a second until stopped; a failing tick is logged and the loop goes on."""
        while not self._stopping:
            await self._sleep(1.0)
            try:
                await self.tick()
            except Exception:
                _LOG.exception("scheduler tick failed")

    def start(self) -> None:
        """Start ``run`` in a task of its own; does nothing when one is running."""
        if self._task is not None and not self._task.done():
            return
        self._stopping = False
        self._task = asyncio.create_task(self.run(), name="scheduler")

    async def stop(self) -> None:
        """Cancel the task ``start`` created and wait for it to end.

        Raises:
            asyncio.CancelledError: The caller was cancelled while waiting.
        """
        self._stopping = True
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        current = asyncio.current_task()
        if current is not None and current.cancelling():
            raise asyncio.CancelledError

    def _prediction_due(self, now: datetime) -> bool:
        if self._dirty is not None or self._last_predicted is None:
            return True
        return (now - self._last_predicted).total_seconds() >= REPREDICT_SECONDS

    async def _maybe_predict(self, now: datetime) -> str | None:
        """Predict when due; return the update reason, or None when nothing was predicted.

        A failed prediction is logged and keeps the previous predictions; the next attempt
        waits ``REPREDICT_SECONDS`` unless the predictions are marked dirty again. A prediction
        that ``invalidate`` asked for is published even when the table is unchanged, so a
        client refetches the table on that event alone.
        """
        if not self._prediction_due(now):
            return None
        asked = self._dirty
        reason = asked or "predicted"
        self._dirty = None
        self._last_predicted = now
        try:
            found, satellites = await self._predict(now)
        except Exception:
            _LOG.exception("pass prediction failed; keeping the previous predictions")
            return None
        self._adopt([p for p in found if p.los > now], satellites)
        if asked is not None:
            self._published = None
        return reason

    async def _predict(self, now: datetime) -> tuple[list[Pass], dict[int, Satellite]]:
        observer = self._observer()
        if observer is None:
            return [], {}
        satellites = await self._catalog.enabled()
        horizon = timedelta(hours=self._settings().scheduler.horizon_hours)
        found: list[Pass] = []
        for satellite in satellites:
            if satellite.elements is None:
                continue
            found += await asyncio.to_thread(
                predict_passes.find_passes, observer, satellite, now, horizon, 0.0
            )
        return found, {s.norad_id: s for s in satellites}

    def _adopt(self, fresh: list[Pass], satellites: dict[int, Satellite]) -> None:
        """Replace the predictions, carrying each remembered pass over to its new key."""
        moves = _moves(self._passes, fresh)
        self._forced = {moves[k] for k in self._forced if k in moves}
        self._finished = {moves[k] for k in self._finished if k in moves}
        self._recorded = {moves[k] for k in self._recorded if k in moves}
        self._failed = {moves[k]: r for k, r in self._failed.items() if k in moves}
        self._lost = {moves[k]: r for k, r in self._lost.items() if k in moves}
        self._started = {i: moves[k] for i, k in self._started.items() if k in moves}
        self._passes = fresh
        self._satellites = satellites

    def _key_of(self, status: TrackStatus) -> PassKey | None:
        """The table key of the tracker's pass: by pass id if the scheduler started it."""
        if status.pass_id is not None and status.pass_id in self._started:
            return self._started[status.pass_id]
        if status.norad_id is None or status.aos is None:
            return None
        match = _near(self._passes, status.norad_id, status.aos)
        return pass_key(match) if match is not None else None

    def _observe_tracker(self, status: TrackStatus) -> None:
        """Note the running pass, and mark the one seen running before as finished.

        A running pass the scheduler did not start, a manual track, is remembered by its pass
        id once it matches a row, so a new prediction carries it over as it does the
        scheduler's own.
        """
        active = status.state in ACTIVE_STATES
        seen = self._seen
        if seen is not None and (not active or status.pass_id != seen.pass_id):
            key = self._key_of(seen)
            if key is not None:
                self._finished.add(key)
            self._seen = None
        if active:
            self._seen = status
            self._remember(status)

    def _remember(self, status: TrackStatus) -> None:
        """Map an active track's pass id to its row the first time it matches one."""
        if status.pass_id is None or status.pass_id in self._started:
            return
        key = self._key_of(status)
        if key is not None:
            self._started[status.pass_id] = key

    def _resolve(self) -> None:
        """Resolve the table; a pass skipped for good stays out of overlaps.

        Skipped for good are a pass whose start failed or that waited out a manual track,
        and an overlap loser once its skip is recorded at its AOS.
        """
        running = self._key_of(self._seen) if self._seen is not None else None
        inputs = ResolveInput(
            passes=[],
            configs=self._catalog.configs(),
            forced=self._forced,
            auto=self._settings().scheduler.auto,
            lead=self._lead(),
            running=running,
            finished=self._finished,
        )
        started = self._finished | {running}
        final = {**self._lost, **self._failed}
        skipped_keys = final.keys() - started
        skipped = [p for p in self._passes if pass_key(p) in skipped_keys]
        rest = [p for p in self._passes if pass_key(p) not in skipped_keys]
        rows = resolve(replace(inputs, passes=rest))
        rows += [
            r.model_copy(update={"status": ScheduleStatus.SKIPPED, "reason": final[pass_key(r)]})
            for r in resolve(replace(inputs, passes=skipped))
        ]
        self._table = sorted(rows, key=lambda r: (r.aos, r.norad_id))

    def _lead(self) -> timedelta:
        return timedelta(seconds=self._settings().scheduler.lead_seconds)

    async def _record_skips(self, now: datetime) -> None:
        """Write each skipped pass whose AOS has arrived to the history, once; it stays skipped."""
        for row in self._table:
            key = pass_key(row)
            if (
                row.status is ScheduleStatus.SKIPPED
                and row.aos <= now
                and key not in self._recorded
            ):
                reason = row.reason or "skipped"
                await self._history.skip(row, reason)
                self._recorded.add(key)
                if key not in self._failed:
                    self._lost[key] = reason

    async def _expire_held(self, now: datetime) -> None:
        """Skip each pass that waited for a manual track until its LOS.

        A held pass whose row is no longer queued or forced is released; one whose row a
        new prediction removed is released before its LOS, when its new row is held anew.
        """
        rows = {pass_key(r): r for r in self._table}
        for key, held in list(self._held.items()):
            row = rows.get(key)
            waiting = row.status in _CONTENDERS if row is not None else held.los <= now
            if not waiting:
                del self._held[key]
            elif held.los <= now:
                del self._held[key]
                await self._skip(held, MANUAL_HOLD_REASON)

    def _due(self, now: datetime) -> ScheduledPass | None:
        lead = self._lead()
        return next(
            (r for r in self._table if r.status in _CONTENDERS and r.aos - lead <= now < r.los),
            None,
        )

    async def _dispatch(self, due: ScheduledPass) -> None:
        """Start, hold, or preempt for the due pass, deciding on a table resolved anew.

        The table is resolved again once the lock is held, so a pass unforced or skipped
        while waiting is left alone. A pass whose LOS passed while waiting is skipped as
        over.
        """
        async with self._lock:
            self._resolve()
            current = next((r for r in self._table if pass_key(r) == pass_key(due)), None)
            if current is None or current.status not in _CONTENDERS:
                return
            due = current
            if self._now() >= due.los:
                await self._skip(due, PASS_OVER_REASON)
                return
            status = self._tracker().status
            if status.state not in ACTIVE_STATES:
                await self._start(due)
            elif status.origin is TrackOrigin.MANUAL:
                self._held[pass_key(due)] = due
            elif due.status is ScheduleStatus.FORCED:
                await self._preempt(status, due)

    async def _start(self, due: ScheduledPass) -> None:
        satellite = self._satellites[due.norad_id]
        try:
            status = await self._tracker().start(
                satellite, _plain(due), origin=TrackOrigin.SCHEDULER
            )
        except TrackBusy:
            return
        except (LocationUnset, KeyError, CommandRejected) as err:
            await self._skip(due, _start_failure(err))
            return
        except Exception as err:
            _LOG.exception("scheduler could not start %s at %s", due.name, due.aos.isoformat())
            await self._skip(due, f"start failed: {err}")
            return
        key = pass_key(due)
        self._held.pop(key, None)
        if status.pass_id is not None:
            self._started[status.pass_id] = key
        self._seen = status
        self._refresh(f"started {due.name}")

    async def _preempt(self, status: TrackStatus, due: ScheduledPass) -> None:
        await self._tracker().stop(f"preempted by {due.name}")
        key = self._key_of(status)
        if key is not None:
            self._finished.add(key)
        self._seen = None
        self._refresh(f"preempted {status.name}")
        await self._start(due)

    async def _skip(self, p: ScheduledPass, reason: str) -> None:
        """Mark a pass skipped by the scheduler itself and record it in the history now."""
        key = pass_key(p)
        self._failed[key] = reason
        await self._history.skip(p, reason)
        self._recorded.add(key)
        self._refresh(f"skipped {p.name}")

    def _signature(self) -> list[tuple[PassKey, ScheduleStatus, str | None]]:
        return [(pass_key(r), r.status, r.reason) for r in self._table]

    def _refresh(self, reason: str) -> None:
        self._resolve()
        self._publish(reason)

    def _publish_if_changed(self, reason: str) -> None:
        if self._signature() != self._published:
            self._publish(reason)

    def _publish(self, reason: str) -> None:
        self._published = self._signature()
        next_pass = self.next_pass
        self._events.publish(
            {
                "type": "schedule.updated",
                "data": {
                    "reason": reason,
                    "next": next_pass.model_dump(mode="json") if next_pass else None,
                    "count": len(self._table),
                },
            }
        )
