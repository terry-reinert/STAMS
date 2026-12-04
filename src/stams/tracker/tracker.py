"""Pass tracker: walks one pass through arming, prepositioning, tracking, and parking."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from skyfield.api import EarthSatellite

from stams.api.events import EventHub
from stams.catalog.models import Satellite
from stams.config import Settings
from stams.drivers.errors import CommandRejected
from stams.drivers.radio import Role
from stams.drivers.rotator import AzEl
from stams.predict.observer import LocationUnset, Observer
from stams.predict.passes import Pass, pass_points
from stams.predict.propagate import Look, look_at, satellite_from_elements
from stams.station.station import Station
from stams.station.supervisor import DeviceUnavailable
from stams.tracker.history import PassHistory
from stams.tracker.path import PathPlan, plan_path
from stams.tracker.rotor import RotatorControl
from stams.tracker.status import ACTIVE_STATES, TrackBusy, TrackState, TrackStatus
from stams.tracker.watchdog import StallWatchdog

_log = logging.getLogger("stams.tracker")

_DEVICE_ERRORS = (DeviceUnavailable, OSError, TimeoutError)


@dataclass(frozen=True)
class _Track:
    p: Pass
    observer: Observer
    sat: EarthSatellite
    control: RotatorControl | None
    plan: PathPlan | None
    pass_id: int = 0

    def aos_command(self) -> AzEl:
        if self.plan is None:
            raise ValueError("a pass without a rotator has no AOS command")
        return self.plan.commanded(self.p.aos_azimuth_deg, 0)


class Tracker:
    """Tracks one pass at a time with the satellite's rotator.

    ``tick`` does one step of work for the current state; ``run`` calls it at the
    configured tick rate until the pass is done or aborted.
    """

    def __init__(  # noqa: PLR0913 - keyword-only collaborators
        self,
        *,
        observer: Callable[[], Observer | None],
        station: Station,
        events: EventHub,
        history: PassHistory,
        settings: Callable[[], Settings],
        now: Callable[[], datetime],
        monotonic: Callable[[], float],
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """Create an idle tracker.

        Args:
            observer: Returns the station observer, or None while the location is unset.
            station: Devices and role selection.
            events: Hub receiving ``track.state``, ``track.tick``, and ``track.alert``.
            history: Pass history store.
            settings: Returns the current settings on every call.
            now: Current UTC-aware time.
            monotonic: Monotonic seconds for the stall watchdog.
            sleep: Awaitable sleep between ticks.
        """
        self._observer = observer
        self._station = station
        self._events = events
        self._history = history
        self._settings = settings
        self._now = now
        self._monotonic = monotonic
        self._sleep = sleep
        self._state = TrackState.IDLE
        self._track: _Track | None = None
        self._watchdog = StallWatchdog.from_config(self._settings().tracker)
        self._readback: AzEl | None = None
        self._look: Look | None = None
        self._reason: str | None = None
        self._task: asyncio.Task[None] | None = None
        self._sleeping = False
        self._stop_requested = False
        self._lock = asyncio.Lock()
        self._handlers = {
            TrackState.ARMED: self._armed,
            TrackState.PREPOSITIONING: self._prepositioning,
            TrackState.TRACKING: self._tracking,
            TrackState.PARKING: self._parking,
        }

    @property
    def status(self) -> TrackStatus:
        """A snapshot of the tracker's state."""
        track = self._track
        p = track.p if track is not None else None
        control = track.control if track is not None else None
        plan = track.plan if track is not None else None
        return TrackStatus(
            state=self._state,
            norad_id=p.norad_id if p is not None else None,
            name=p.name if p is not None else None,
            aos=p.aos if p is not None else None,
            los=p.los if p is not None else None,
            max_elevation_deg=p.max_elevation_deg if p is not None else None,
            rotator=control.name if control is not None else None,
            path_mode=plan.mode if plan is not None else None,
            crosses_stop=plan.crosses_stop if plan is not None else False,
            commanded=control.commanded if control is not None else None,
            readback=self._readback,
            look=self._look,
            command_count=control.command_count if control is not None else 0,
            reason=self._reason,
            pass_id=track.pass_id if track is not None else None,
        )

    async def start(self, satellite: Satellite, p: Pass) -> TrackStatus:
        """Arm a track of one pass and start ticking.

        Args:
            satellite: The satellite making the pass.
            p: The pass to track.

        Returns:
            The status after arming.

        Raises:
            TrackBusy: A track is already running.
            LocationUnset: The station location is not set.
            KeyError: The satellite has no elements.
        """
        async with self._lock:
            if self._state in ACTIVE_STATES:
                raise TrackBusy
            await self._end_task()
            track = self._prepare(satellite, p)
            control = track.control
            devices = {Role.ROTATOR.value: control.name} if control is not None else {}
            self._track = replace(track, pass_id=await self._history.start(p, devices))
            self._watchdog = StallWatchdog.from_config(self._settings().tracker)
            self._readback = self._look = self._reason = None
            self._enter(TrackState.ARMED)
            self._stop_requested = False
            self._task = asyncio.create_task(self.run())
            self._task.add_done_callback(_log_failure)
            return self.status

    async def stop(self, reason: str = "stopped by operator") -> None:
        """Abort a running track and halt its rotator; does nothing when none runs.

        A tick in progress is allowed to finish first, so no device call is cut off.

        Args:
            reason: Recorded as the reason the track ended.
        """
        async with self._lock:
            await self._end_task()
            if self._state in ACTIVE_STATES:
                await self._finish(TrackState.ABORTED, reason)
                await self._halt_rotator()

    async def preposition(self, satellite: Satellite, p: Pass) -> AzEl:
        """Point the satellite's rotator where a pass will rise, without tracking it.

        Args:
            satellite: The satellite making the pass.
            p: The pass to prepare for.

        Returns:
            The commanded position in the antenna frame.

        Raises:
            TrackBusy: A track is running.
            LocationUnset: The station location is not set.
            KeyError: The satellite has no elements.
            CommandRejected: No rotator serves the satellite.
        """
        async with self._lock:
            if self._state in ACTIVE_STATES:
                raise TrackBusy
            track = self._prepare(satellite, p)
            if track.control is None:
                raise CommandRejected("no rotator for satellite", field="body.norad_id")
            target = track.aos_command()
            await track.control.force(target)
            return target

    async def tick(self) -> None:
        """Do one step of work for the current state, then publish ``track.tick``."""
        handler = self._handlers.get(self._state)
        track = self._track
        if handler is None or track is None:
            return
        await handler(track)
        self._publish("track.tick")

    async def run(self) -> None:
        """Tick at the configured rate until the track ends or a stop is requested.

        Raises:
            Exception: Any error a tick does not handle, after the track is aborted
                with its message and the rotator halted.
        """
        try:
            while self._state in ACTIVE_STATES and not self._stop_requested:
                self._sleeping = True
                try:
                    await self._sleep(1 / self._settings().tick_rate_hz)
                finally:
                    self._sleeping = False
                await self.tick()
        except Exception as err:
            if self._state in ACTIVE_STATES:
                await self._finish(TrackState.ABORTED, str(err) or type(err).__name__)
                await self._halt_rotator()
            raise

    async def _end_task(self) -> None:
        """End the run task: cancel it asleep, else let it stop after the current tick."""
        task, self._task = self._task, None
        if task is None:
            return
        self._stop_requested = True
        if self._sleeping:
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _halt_rotator(self) -> None:
        """Stop the track's rotator, logging rather than raising when it cannot be reached."""
        control = self._track.control if self._track is not None else None
        if control is None:
            return
        try:
            await control.stop()
        except (*_DEVICE_ERRORS, CommandRejected) as err:
            _log.warning("%s: stop failed: %r", control.name, err)

    def _prepare(self, satellite: Satellite, p: Pass) -> _Track:
        observer = self._observer()
        if observer is None:
            raise LocationUnset
        if satellite.elements is None:
            raise KeyError(f"no elements for satellite {satellite.norad_id}")
        sat = satellite_from_elements(satellite.elements)
        name = self._station.rotator_for(satellite)
        if name is None:
            return _Track(p, observer, sat, None, None)
        settings = self._settings()
        supervisor = self._station.supervisor(name)
        control = RotatorControl(supervisor, supervisor.config, settings.tracker)
        points = pass_points(observer, sat, p, step_s=1)
        plan = plan_path(
            [look.azimuth_deg for look in points],
            [look.elevation_deg for look in points],
            control.caps,
            settings.tracker.flip_elevation_deg,
        )
        return _Track(p, observer, sat, control, plan)

    async def _armed(self, track: _Track) -> None:
        now = self._now()
        if now >= track.p.los:
            await self._finish(TrackState.ABORTED, "pass over")
            return
        lead = timedelta(seconds=self._settings().scheduler.lead_seconds)
        if now < track.p.aos - lead:
            return
        if now >= track.p.aos:
            self._enter(TrackState.TRACKING)
            await self._tracking(track)
            return
        self._enter(TrackState.PREPOSITIONING)
        control = track.control
        if control is not None:
            await self._guard(control, lambda: control.force(track.aos_command()))

    async def _prepositioning(self, track: _Track) -> None:
        control = track.control
        if control is not None:
            if control.commanded is None:
                target = track.aos_command()
                if not await self._guard(control, lambda: control.force(target)):
                    return
            if not await self._follow(control):
                return
        if self._now() >= track.p.aos:
            self._enter(TrackState.TRACKING)

    async def _tracking(self, track: _Track) -> None:
        now = self._now()
        control, plan = track.control, track.plan
        if now >= track.p.los:
            await self._at_los(control)
            return
        look = look_at(track.observer, track.sat, now)
        self._look = look
        if control is None or plan is None:
            return
        target = plan.commanded(look.azimuth_deg, max(look.elevation_deg, 0))
        if await self._guard(control, lambda: control.command(target, look.elevation_deg)):
            await self._follow(control)

    async def _at_los(self, control: RotatorControl | None) -> None:
        if control is None:
            await self._finish(TrackState.DONE, "pass complete")
        elif self._settings().scheduler.park_at_los:
            self._enter(TrackState.PARKING)
        else:
            await self._finish(TrackState.DONE, "held at LOS")

    async def _parking(self, track: _Track) -> None:
        """Park the rotator; a refused park still completes the pass, which is over."""
        control = track.control
        reason = "parked"
        if control is None:
            await self._finish(TrackState.DONE, reason)
            return

        async def park() -> None:
            nonlocal reason
            try:
                await control.park()
            except CommandRejected as err:
                reason = f"park refused: {err}"

        if await self._guard(control, park):
            await self._finish(TrackState.DONE, reason)

    async def _guard(
        self, control: RotatorControl, action: Callable[[], Awaitable[object]]
    ) -> bool:
        """Run a rotator action; report whether it succeeded.

        A refused command aborts the pass. A device error counts as a failed
        readback and trips the watchdog once failures have lasted long enough.
        """
        try:
            await action()
        except CommandRejected as err:
            await self._halt_rotator()
            await self._finish(TrackState.ABORTED, str(err))
            return False
        except _DEVICE_ERRORS as err:
            _log.warning("%s: rotator call failed: %r", control.name, err)
            if self._watchdog.readback_failed(self._monotonic()):
                await self._trip(control)
            return False
        return True

    async def _follow(self, control: RotatorControl) -> bool:
        """Read the rotator back and feed the watchdog; report whether the pass goes on."""

        async def read() -> None:
            self._readback = await control.readback()

        if not await self._guard(control, read):
            return False
        commanded, readback = control.commanded, self._readback
        if commanded is None or readback is None:
            return True
        if self._watchdog.observe(self._monotonic(), commanded, readback):
            await self._trip(control)
            return False
        return True

    async def _trip(self, control: RotatorControl) -> None:
        reason = self._watchdog.reason or "rotator stalled"
        await control.fault(reason)
        alert = {"reason": reason, "rotator": control.name, "norad_id": self.status.norad_id}
        self._events.publish({"type": "track.alert", "data": alert})
        await self._finish(TrackState.ABORTED, reason)

    def _enter(self, state: TrackState) -> None:
        self._state = state
        self._publish("track.state")

    async def _finish(self, state: TrackState, reason: str) -> None:
        self._reason = reason
        self._enter(state)
        track = self._track
        if track is None:
            return
        outcome = "completed" if state is TrackState.DONE else "aborted"
        command_count = self.status.command_count
        await self._history.finish(track.pass_id, outcome, reason, command_count)

    def _publish(self, kind: str) -> None:
        self._events.publish({"type": kind, "data": self.status.model_dump(mode="json")})


def _log_failure(task: asyncio.Task[None]) -> None:
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        _log.error("track run failed", exc_info=error)
