"""The scheduler loop: predicts passes, decides which to track, and starts them unattended.

Each tick the scheduler predicts the passes of every enabled satellite when its
predictions are marked dirty or are half an hour old, resolves the schedule table, and
starts the pass that is due. Each satellite is predicted on its own: one whose prediction
fails keeps its previous passes and is predicted again a minute later. Every row of the
table has one status:

- ``candidate``: predicted, but not to be tracked: not enabled, auto off, below the
  satellite's minimum elevation, or not trackable.
- ``queued``: to be tracked unattended.
- ``forced``: to be tracked because the operator forced it, even with auto off.
- ``skipped``: not to be tracked: it lost an overlap, its start failed, or a manual track
  held the station until its LOS. A skipped pass is written to the pass history once,
  when its AOS arrives, or at once when its start failed; a failed write is logged once
  and tried again a minute later, from its AOS.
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
PREDICT_RETRY_SECONDS = 60.0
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
        self._unannounced: str | None = None
        self._last_predicted: datetime | None = None
        self._retry_from: datetime | None = None
        self._unpredicted: frozenset[int] | None = None
        self._failing: set[int] = set()
        self._unwritten: dict[PassKey, datetime] = {}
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

        The first prediction to succeed after this is published even when the table is
        unchanged, so a client refetches the table on that event alone.

        Args:
            reason: Published as the reason of the update that prediction causes.
        """
        self._dirty = reason
        self._unannounced = reason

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
                self._unwritten.pop(key, None)
            self._forced.add(key)
        else:
            self._forced.discard(key)
        self._refresh("forced" if forced else "unforced")
        return next(r for r in self._table if pass_key(r) == key)

    async def tick(self) -> None:
        """Predict if due, resolve the table, start the due pass, and record skips.

        Skips are written to the history after the due pass is dispatched, so a failed
        write never holds up a start.
        """
        now = self._now()
        predicted = await self._maybe_predict(now)
        self._observe_tracker(self._tracker().status)
        self._resolve()
        self._publish_if_changed(predicted or "tracker")
        self._settle_losers(now)
        await self._expire_held(now)
        due = self._due(now)
        if due is not None:
            await self._dispatch(due)
        await self._write_skips(now)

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
        return abs(now - self._last_predicted).total_seconds() >= REPREDICT_SECONDS

    def _retry_due(self, now: datetime) -> bool:
        if self._retry_from is None:
            return False
        return abs(now - self._retry_from).total_seconds() >= PREDICT_RETRY_SECONDS

    async def _maybe_predict(self, now: datetime) -> str | None:
        """Predict when due; return the update reason, or None when nothing was predicted.

        A full prediction is due when the predictions are marked dirty or
        ``REPREDICT_SECONDS`` old; otherwise the satellites whose prediction failed are
        predicted again ``PREDICT_RETRY_SECONDS`` after the failure. A failed satellite
        keeps its previous passes; a prediction that fails as a whole is logged, keeps every
        previous pass, and is retried the same way. The first prediction to succeed after
        ``invalidate``, a retry included, is published as that request's update.
        """
        if self._prediction_due(now):
            reason = self._dirty or "predicted"
            self._dirty = None
            self._last_predicted = now
            only = None
        elif self._retry_due(now):
            reason = self._unannounced or "predicted"
            only = self._unpredicted
        else:
            return None
        self._retry_from, self._unpredicted = None, None
        try:
            found, satellites, failed = await self._predict(now, only)
        except Exception:
            _LOG.exception("pass prediction failed; keeping the previous predictions")
            self._retry_from, self._unpredicted = now, only
            return None
        if failed:
            self._retry_from, self._unpredicted = now, frozenset(failed)
        attempted = satellites.keys() if only is None else satellites.keys() & only
        predicted = attempted - failed
        kept = [p for p in self._passes if p.norad_id in satellites.keys() - predicted]
        self._adopt([p for p in found + kept if p.los > now], satellites)
        self._announce()
        return reason

    def _announce(self) -> None:
        """Publish a successful prediction that ``invalidate`` asked for, changed or not.

        The request stays pending while a newer one waits, so that prediction publishes too.
        """
        if self._unannounced is None:
            return
        self._published = None
        if self._dirty is None:
            self._unannounced = None

    async def _predict(
        self, now: datetime, only: frozenset[int] | None
    ) -> tuple[list[Pass], dict[int, Satellite], set[int]]:
        """Predict each enabled satellite, or those in ``only``, on its own.

        Returns:
            The passes found, every enabled satellite by catalog number, and the catalog
            numbers whose prediction failed.
        """
        observer = self._observer()
        if observer is None:
            return [], {}, set()
        satellites = await self._catalog.enabled()
        horizon = timedelta(hours=self._settings().scheduler.horizon_hours)
        found: list[Pass] = []
        failed: set[int] = set()
        for satellite in satellites:
            if satellite.elements is None or (only is not None and satellite.norad_id not in only):
                continue
            passes = await self._predict_one(observer, satellite, now, horizon)
            if passes is None:
                failed.add(satellite.norad_id)
            else:
                found += passes
        return found, {s.norad_id: s for s in satellites}, failed

    async def _predict_one(
        self, observer: Observer, satellite: Satellite, now: datetime, horizon: timedelta
    ) -> list[Pass] | None:
        """Predict one satellite; return None when it fails.

        The first failure of a streak is logged with its traceback, each repeat at debug,
        and the first success after a streak at info.
        """
        norad_id = satellite.norad_id
        try:
            passes = await asyncio.to_thread(
                predict_passes.find_passes, observer, satellite, now, horizon, 0.0
            )
        except Exception as err:
            if norad_id in self._failing:
                _LOG.debug(
                    "pass prediction for %s (%d) failed again: %s", satellite.name, norad_id, err
                )
            else:
                self._failing.add(norad_id)
                _LOG.exception(
                    "pass prediction failed for %s (%d); keeping its previous passes",
                    satellite.name,
                    norad_id,
                )
            return None
        if norad_id in self._failing:
            self._failing.discard(norad_id)
            _LOG.info("pass prediction for %s (%d) recovered", satellite.name, norad_id)
        return passes

    def _adopt(self, fresh: list[Pass], satellites: dict[int, Satellite]) -> None:
        """Replace the predictions, carrying each remembered pass over to its new key."""
        moves = _moves(self._passes, fresh)
        self._forced = {moves[k] for k in self._forced if k in moves}
        self._finished = {moves[k] for k in self._finished if k in moves}
        self._recorded = {moves[k] for k in self._recorded if k in moves}
        for key in self._unwritten.keys() - moves.keys():
            _LOG.info(
                "giving up recording skipped pass %d at %s: no longer predicted",
                key[0],
                key[1].isoformat(),
            )
        self._unwritten = {moves[k]: t for k, t in self._unwritten.items() if k in moves}
        self._failing &= satellites.keys()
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

    def _settle_losers(self, now: datetime) -> None:
        """Keep each overlap loser whose AOS has arrived skipped for good."""
        for row in self._table:
            key = pass_key(row)
            if (
                row.status is ScheduleStatus.SKIPPED
                and row.aos <= now
                and key not in self._failed
                and key not in self._lost
            ):
                self._lost[key] = row.reason or "skipped"

    async def _write_skips(self, now: datetime) -> None:
        """Write each skipped pass whose AOS has arrived to the history, once."""
        for row in self._table:
            if (
                row.status is ScheduleStatus.SKIPPED
                and row.aos <= now
                and pass_key(row) not in self._recorded
                and self._write_due(pass_key(row), now)
            ):
                await self._write_skip(row, row.reason or "skipped")

    def _write_due(self, key: PassKey, now: datetime) -> bool:
        failed_at = self._unwritten.get(key)
        if failed_at is None:
            return True
        return abs(now - failed_at).total_seconds() >= PREDICT_RETRY_SECONDS

    async def _write_skip(self, p: ScheduledPass, reason: str) -> None:
        """Write one skip to the history; a failed write is logged once and retried later.

        A pass whose write failed stays unrecorded, so ``_write_skips`` tries it again
        ``PREDICT_RETRY_SECONDS`` after each failure, from its AOS.
        """
        key = pass_key(p)
        try:
            await self._history.skip(p, reason)
        except Exception:
            if key not in self._unwritten:
                _LOG.exception(
                    "could not record skipped pass %s at %s; retrying",
                    p.name,
                    p.aos.isoformat(),
                )
            self._unwritten[key] = self._now()
            return
        if self._unwritten.pop(key, None) is not None:
            _LOG.info("recorded skipped pass %s at %s after retrying", p.name, p.aos.isoformat())
        self._recorded.add(key)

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
        """Mark a pass skipped by the scheduler itself and record it in the history now.

        A failed write is retried from the pass's AOS, once every ``PREDICT_RETRY_SECONDS``.
        """
        self._failed[pass_key(p)] = reason
        await self._write_skip(p, reason)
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
