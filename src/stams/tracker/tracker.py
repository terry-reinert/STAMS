"""Pass tracker: walks one pass through arming, prepositioning, tracking, and parking.

From prepositioning until LOS each tick also Doppler-tunes the pass's radios.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime, timedelta

from stams.api.events import EventHub
from stams.catalog.models import Satellite, Transponder
from stams.config import Settings
from stams.doppler.engine import Calibration
from stams.drivers.errors import CommandRejected
from stams.drivers.rotator import AzEl
from stams.errors import ConfigError
from stams.predict.observer import Observer
from stams.predict.passes import Pass
from stams.predict.propagate import Look, look_at
from stams.station.station import Station
from stams.station.supervisor import DeviceUnavailable
from stams.tracker.history import PassHistory
from stams.tracker.park import ParkProgress, ParkSettle
from stams.tracker.radio_step import RadioStep
from stams.tracker.rotor import RotatorControl
from stams.tracker.snapshot import snapshot
from stams.tracker.status import (
    ACTIVE_STATES,
    TrackBusy,
    TrackIdle,
    TrackOrigin,
    TrackState,
    TrackStatus,
)
from stams.tracker.track import Track, prepare_track
from stams.tracker.watchdog import StallWatchdog

_log = logging.getLogger("stams.tracker")

_DEVICE_ERRORS = (DeviceUnavailable, OSError, TimeoutError)
_TICKING_STATES = frozenset({TrackState.PREPOSITIONING, TrackState.TRACKING, TrackState.PARKING})
_TUNING_STATES = frozenset({TrackState.PREPOSITIONING, TrackState.TRACKING})
DIAL_MARGIN_HZ = 50_000


class Tracker:
    """Tracks one pass at a time with the satellite's rotator and radios.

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
        self._track: Track | None = None
        self._origin = TrackOrigin.MANUAL
        self._tracker_config = self._settings().tracker
        self._watchdog = StallWatchdog.from_config(self._tracker_config)
        self._tuning = self._settings().doppler.tuning
        self._radio_step: RadioStep | None = None
        self._readback: AzEl | None = None
        self._look: Look | None = None
        self._reason: str | None = None
        self._park_home: AzEl | None = None
        self._park_settle: ParkSettle | None = None
        self._task: asyncio.Task[None] | None = None
        self._sleeping = False
        self._stop_requested = False
        self._ticking = False
        self._tick_done = asyncio.Event()
        self._lock = asyncio.Lock()
        self._handlers = {
            TrackState.ARMED: self._armed,
            TrackState.PREPOSITIONING: self._prepositioning,
            TrackState.TRACKING: self._tracking,
            TrackState.PARKING: self._parking,
        }

    @property
    def status(self) -> TrackStatus:
        """A snapshot of the tracker's state.

        ``tuning`` is the running track's snapshot, else the current setting.
        """
        tuning = self._tuning if self._state in ACTIVE_STATES else self._settings().doppler.tuning
        return snapshot(
            state=self._state,
            track=self._track,
            step=self._radio_step,
            readback=self._readback,
            look=self._look,
            reason=self._reason,
            tuning=tuning,
            origin=self._origin,
        )

    async def start(
        self,
        satellite: Satellite,
        p: Pass,
        *,
        transponder_uuid: str | None = None,
        origin: TrackOrigin = TrackOrigin.MANUAL,
    ) -> TrackStatus:
        """Arm a track of one pass and start ticking.

        The ``[tracker]`` and ``[doppler]`` settings in force now apply to the whole pass.

        Args:
            satellite: The satellite making the pass.
            p: The pass to track.
            transponder_uuid: Transponder to tune, or None for the satellite's default.
            origin: Who is starting the track.

        Returns:
            The status after arming.

        Raises:
            TrackBusy: A track is already running.
            LocationUnset: The station location is not set.
            KeyError: The satellite has no elements, or no transponder has that uuid.
        """
        async with self._lock:
            if self._state in ACTIVE_STATES:
                raise TrackBusy
            await self._end_task()
            settings = self._settings()
            track = await prepare_track(
                self._observer(),
                self._station,
                settings,
                satellite,
                p,
                transponder_uuid=transponder_uuid,
            )
            uuid = track.transponder.uuid if track.transponder is not None else None
            pass_id = await self._history.start(p, track.devices(), transponder_uuid=uuid)
            self._track = replace(track, pass_id=pass_id)
            self._tracker_config = settings.tracker
            self._watchdog = StallWatchdog.from_config(settings.tracker)
            self._tuning = settings.doppler.tuning
            self._radio_step = RadioStep.for_track(
                track, self._events, settings.doppler, monotonic=self._monotonic
            )
            self._origin = origin
            self._readback = self._look = self._reason = None
            self._park_home = self._park_settle = None
            self._enter(TrackState.ARMED)
            self._stop_requested = False
            self._task = asyncio.create_task(self.run())
            self._task.add_done_callback(_log_failure)
            return self.status

    def set_dial(self, f_down_sat: int) -> None:
        """Move the satellite-frame downlink of the running track from the next tick on.

        Args:
            f_down_sat: New satellite-frame downlink in hertz.

        Raises:
            TrackIdle: No track is running, the pass is over, or the running track tunes
                no radios.
            ConfigError: ``f_down_sat`` is more than ``DIAL_MARGIN_HZ`` outside the
                transponder's downlink, at field ``body.f_down_sat_hz``.
        """
        step = self._tuning_step()
        if self._track is not None:
            _check_dial(self._track.transponder, f_down_sat)
        step.doppler.set_dial(f_down_sat)

    def set_calibration(self, calibration: Calibration) -> None:
        """Replace the radio offsets of the running track from the next tick on.

        Args:
            calibration: New radio offsets.

        Raises:
            TrackIdle: No track is running, the pass is over, or the running track tunes
                no radios.
        """
        self._tuning_step().doppler.set_calibration(calibration)

    def require_tuning(self) -> None:
        """Check that a running track still tunes radios, as ``set_dial`` requires.

        Raises:
            TrackIdle: No track is running, the pass is over, or the running track tunes
                no radios.
        """
        self._tuning_step()

    def _tuning_step(self) -> RadioStep:
        if self._state not in ACTIVE_STATES:
            raise TrackIdle
        if self._state is TrackState.PARKING:
            raise TrackIdle("the pass is over and the rotator is parking")
        if self._radio_step is None:
            raise TrackIdle("the running track has no transponder to tune")
        return self._radio_step

    async def stop(self, reason: str = "stopped by operator") -> None:
        """End a running track and halt its rotator; does nothing when none runs.

        A track stopped before LOS is aborted with ``reason``. A track already parking
        tracked its whole pass, so it completes with ``park cut short: <reason>`` and the
        rest of the park is abandoned. A tick in progress is allowed to finish first, so
        no device call is cut off.

        Args:
            reason: Recorded as the reason the track ended.
        """
        async with self._lock:
            await self._end_task()
            if self._state is TrackState.PARKING:
                await self._halt_rotator()
                await self._finish(TrackState.DONE, f"park cut short: {reason}")
            elif self._state in ACTIVE_STATES:
                await self._abort(reason)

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
            track = await prepare_track(
                self._observer(), self._station, self._settings(), satellite, p, with_radios=False
            )
            if track.control is None:
                raise CommandRejected("no rotator for satellite", field="body.norad_id")
            target = track.aos_command()
            await track.control.force(target)
            return target

    async def tick(self) -> None:
        """Do one step of work for the current state.

        ``track.tick`` is published when the tick began or ended prepositioning,
        tracking, or parking; an armed tracker waiting for its lead time stays quiet.
        """
        self._ticking = True
        try:
            await self._tick()
        finally:
            self._ticking = False
            done, self._tick_done = self._tick_done, asyncio.Event()
            done.set()

    async def _tick(self) -> None:
        before = self._state
        handler = self._handlers.get(before)
        track = self._track
        if handler is None or track is None:
            return
        await handler(track)
        if before in _TICKING_STATES or self._state in _TICKING_STATES:
            self._publish("track.tick")

    async def next_tick(self, within: float) -> bool:
        """Wait for a tick that began after this call to complete.

        Args:
            within: Seconds to wait, on the tracker's sleep, before giving up.

        Returns:
            True when such a tick completed in time, False when the wait ran out.
        """
        pending = self._tick_done
        extra = self._ticking

        async def completed() -> None:
            await pending.wait()
            if extra:
                await self._tick_done.wait()

        ticks = asyncio.ensure_future(completed())
        timer = asyncio.ensure_future(self._sleep(within))
        try:
            await asyncio.wait({ticks, timer}, return_when=asyncio.FIRST_COMPLETED)
            return ticks.done()
        finally:
            ticks.cancel()
            timer.cancel()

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
                await self._abort(str(err) or type(err).__name__)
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

    async def _abort(self, reason: str) -> None:
        """Halt the rotator, then record the track as aborted.

        The halt comes first so a failing history write cannot leave the rotator moving.
        """
        await self._halt_rotator()
        await self._finish(TrackState.ABORTED, reason)

    async def _halt_rotator(self) -> None:
        """Stop the track's rotator, logging rather than raising when it cannot be reached."""
        control = self._track.control if self._track is not None else None
        if control is None:
            return
        try:
            await control.stop()
        except (*_DEVICE_ERRORS, CommandRejected) as err:
            _log.warning("%s: stop failed: %r", control.name, err)

    async def _armed(self, track: Track) -> None:
        now = self._now()
        if now >= track.p.los:
            await self._finish(TrackState.ABORTED, "pass over")
            return
        lead = timedelta(seconds=self._settings().scheduler.lead_seconds)
        if now < track.p.aos - lead:
            return
        if now >= track.p.aos:
            self._enter(TrackState.TRACKING)
            await self._signal_aos()
            await self._tracking(track)
            return
        self._enter(TrackState.PREPOSITIONING)
        control = track.control
        if control is not None:
            await self._guard(control, lambda: control.force(track.aos_command()))
        await self._tune(track)

    async def _prepositioning(self, track: Track) -> None:
        pointed = await self._point_at_aos(track)
        await self._tune(track)
        if pointed and self._now() >= track.p.aos:
            self._enter(TrackState.TRACKING)
            await self._signal_aos()

    async def _point_at_aos(self, track: Track) -> bool:
        """Hold the rotator at the AOS position; report whether it is on its way there."""
        control = track.control
        if control is None:
            return True
        if control.commanded is None:
            target = track.aos_command()
            if not await self._guard(control, lambda: control.force(target)):
                return False
        return await self._follow(control)

    async def _tracking(self, track: Track) -> None:
        now = self._now()
        control, plan = track.control, track.plan
        if now >= track.p.los:
            await self._at_los(control)
            return
        look = look_at(track.observer, track.sat, now)
        self._look = look
        if control is not None and plan is not None:
            target = plan.commanded(look.azimuth_deg, max(look.elevation_deg, 0))
            if await self._guard(control, lambda: control.command(target, look.elevation_deg)):
                await self._follow(control)
        await self._tune(track, look)

    async def _tune(self, track: Track, look: Look | None = None) -> None:
        """Run the radio step after the rotator step while the pass is still on."""
        step = self._radio_step
        if step is None or self._state not in _TUNING_STATES:
            return
        if look is None:
            look = look_at(track.observer, track.sat, self._now())
        await step.tick(look.range_rate_m_s)

    async def _at_los(self, control: RotatorControl | None) -> None:
        if control is None:
            await self._finish(TrackState.DONE, "pass complete")
        elif self._settings().scheduler.park_at_los:
            self._enter(TrackState.PARKING)
        else:
            await self._finish(TrackState.DONE, "held at LOS")

    async def _parking(self, track: Track) -> None:
        """Send the park, then follow the readback until the rotator is home."""
        control = track.control
        if control is None:
            await self._finish(TrackState.DONE, "parked")
        elif self._park_home is not None:
            await self._follow_home(control, self._park_home)
        elif self._park_settle is not None:
            await self._settle(control, self._park_settle)
        else:
            await self._send_park(control)

    async def _send_park(self, control: RotatorControl) -> None:
        """Send the park command and choose how to verify it.

        A refused park completes the pass, which is over. A reported home is followed
        with the watchdog; an unreported one is verified by motion.
        """
        refusal: str | None = None

        async def park() -> None:
            nonlocal refusal
            try:
                await control.park()
            except CommandRejected as err:
                refusal = f"park refused: {err}"

        if not await self._guard(control, park):
            return
        if refusal is not None:
            await self._finish(TrackState.DONE, refusal)
            return
        self._watchdog.reset()
        self._park_home = control.commanded
        if self._park_home is None:
            self._park_settle = ParkSettle.from_config(self._tracker_config, self._monotonic())

    async def _follow_home(self, control: RotatorControl, home: AzEl) -> None:
        """Feed the watchdog; the pass is parked once the readback is within ``stall_deg``."""
        if not await self._read(control) or self._readback is None:
            return
        if self._watchdog.observe(self._monotonic(), home, self._readback):
            await self._trip(control)
        elif self._watchdog.arrived(home, self._readback):
            await self._finish(TrackState.DONE, "parked")

    async def _settle(self, control: RotatorControl, settle: ParkSettle) -> None:
        """Verify a park with an unreported home by the motion of its readbacks."""
        if not await self._read(control) or self._readback is None:
            return
        progress = settle.observe(self._monotonic(), self._readback)
        if progress is ParkProgress.SETTLED:
            await self._finish(TrackState.DONE, "parked")
        elif progress is ParkProgress.UNVERIFIED:
            _log.warning("%s: %s", control.name, settle.unverified_reason)
            await self._finish(TrackState.DONE, settle.unverified_reason)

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
            await self._abort(str(err))
            return False
        except _DEVICE_ERRORS as err:
            _log.warning("%s: rotator call failed: %r", control.name, err)
            if self._watchdog.readback_failed(self._monotonic()):
                await self._trip(control)
            return False
        return True

    async def _read(self, control: RotatorControl) -> bool:
        """Read the rotator back into ``_readback``; report whether the read succeeded."""

        async def read() -> None:
            self._readback = await control.readback()

        return await self._guard(control, read)

    async def _follow(self, control: RotatorControl) -> bool:
        """Read the rotator back and feed the watchdog; report whether the pass goes on."""
        if not await self._read(control):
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

    async def _signal_aos(self) -> None:
        if self._radio_step is not None:
            await self._radio_step.aos()

    async def _signal_los(self) -> None:
        if self._radio_step is not None:
            await self._radio_step.los()

    async def _finish(self, state: TrackState, reason: str) -> None:
        self._reason = reason
        self._enter(state)
        track = self._track
        if track is None:
            return
        await self._signal_los()
        outcome = "completed" if state is TrackState.DONE else "aborted"
        command_count = self.status.command_count
        step = self._radio_step
        retunes = step.radios.retune_count if step is not None else None
        await self._history.finish(
            track.pass_id, outcome, reason, command_count, retune_count=retunes
        )

    def _publish(self, kind: str) -> None:
        self._events.publish({"type": kind, "data": self.status.model_dump(mode="json")})


def _check_dial(transponder: Transponder | None, f_down_sat: int) -> None:
    """Refuse a dial more than ``DIAL_MARGIN_HZ`` outside the transponder's downlink edges."""
    if transponder is None:
        return
    low = transponder.downlink_low_hz
    high = transponder.downlink_high_hz
    low = high if low is None else low
    high = low if high is None else high
    if low is None or high is None:
        return
    if low - DIAL_MARGIN_HZ <= f_down_sat <= high + DIAL_MARGIN_HZ:
        return
    message = (
        f"{f_down_sat} Hz is more than {DIAL_MARGIN_HZ} Hz outside the transponder's "
        f"downlink of {low} to {high} Hz"
    )
    raise ConfigError.of("body.f_down_sat_hz", message)


def _log_failure(task: asyncio.Task[None]) -> None:
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        _log.error("track run failed", exc_info=error)
