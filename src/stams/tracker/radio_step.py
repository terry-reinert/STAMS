"""Radio work of a tracked pass: configure each radio, then Doppler-tune every tick.

No radio failure stops a pass. A radio that fails is logged, alerted once per
pass, and left alone until the retry interval has passed on the monotonic clock.
A radio is read and tuned only once it is configured, and it is configured again
after its connection is replaced, since a reconnected radio may have lost its
roles, modes, and tone. With tuning ``off`` nothing is configured or tuned, and
the dials are only read.

At AOS each radio whose application records is told to start, and at LOS to stop,
unless tuning is ``off``. A radio that fails either command is handled like any
other failing radio.
"""

import logging
from collections.abc import Callable
from dataclasses import replace
from typing import Self

from stams.api.events import EventHub
from stams.config import DopplerConfig, TuningMode
from stams.doppler.engine import DopplerController, TuneDecision
from stams.doppler.frames import Side
from stams.doppler.radios import RadioControl, RadioError, failure_text
from stams.tracker.track import Track

_log = logging.getLogger("stams.tracker")

type Alert = Callable[[str, str], None]


class RadioStep:
    """Configures and Doppler-tunes the radios of one pass.

    Attributes:
        radios: The pass's radios.
        doppler: The pass's Doppler controller.
        last: The most recent tuning decision, None before the first tick.
    """

    def __init__(
        self,
        radios: RadioControl,
        doppler: DopplerController,
        config: DopplerConfig,
        *,
        monotonic: Callable[[], float],
        alert: Alert,
    ) -> None:
        """Prepare the step; nothing is sent until the first tick.

        Args:
            radios: The pass's radios.
            doppler: The pass's Doppler controller.
            config: Doppler settings snapshotted for the pass.
            monotonic: Monotonic seconds for the retry clock.
            alert: Called with a device name and reason the first time that device fails.
        """
        self.radios = radios
        self.doppler = doppler
        self.last: TuneDecision | None = None
        self._retry_seconds = config.radio_retry_seconds
        self._sends_down = config.tuning.sends_down
        self._monotonic = monotonic
        self._alert = alert
        tunes = config.tuning is not TuningMode.OFF
        self._tunes = tunes
        self._unconfigured: set[str] = set(radios.devices) if tunes else set()
        self._connections: dict[str, int | None] = {}
        self._retry_at: dict[str, float] = {}
        self._alerted: set[str] = set()
        self._behind: set[str] = set()
        self._recording_sent = False
        self._recording_stopped = False

    @classmethod
    def for_track(
        cls,
        track: Track,
        events: EventHub,
        config: DopplerConfig,
        *,
        monotonic: Callable[[], float],
    ) -> Self | None:
        """Build the step for a track's radios, alerting through ``track.alert`` events.

        Args:
            track: The prepared track.
            events: Hub receiving one ``track.alert`` per failing radio.
            config: Doppler settings snapshotted for the pass.
            monotonic: Monotonic seconds for the retry clock.

        Returns:
            The step, or None when the track tunes no radios.
        """
        if track.radios is None or track.doppler is None:
            return None
        norad_id = track.p.norad_id

        def alert(device: str, reason: str) -> None:
            data = {"reason": reason, "device": device, "norad_id": norad_id}
            events.publish({"type": "track.alert", "data": data})

        return cls(track.radios, track.doppler, config, monotonic=monotonic, alert=alert)

    async def tick(self, range_rate_m_s: float) -> None:
        """Configure the radios if still due, then read, decide, and tune once.

        Args:
            range_rate_m_s: Range rate in metres per second at the current time.
        """
        await self._configure_when_due()
        down = await self._read(Side.DOWNLINK)
        up = await self._read(Side.UPLINK)
        self.last = self.doppler.tick(range_rate_m_s, down_readback=down, up_readback=up)
        await self._tune(self.last)

    async def aos(self) -> None:
        """Start the recorders once, skipping radios resting after a failure.

        Sends nothing when tuning is ``off`` or no recording radio is available, and
        then ``los`` sends nothing either. A failure is logged and alerted, never raised.
        """
        if self._recording_sent or self._recording_stopped or not self._tunes:
            return
        resting = self._resting()
        due = [d for d in self.radios.recording_devices if d not in resting]
        if not due:
            return
        self._recording_sent = True
        await self._set_recording(True, due)

    async def los(self) -> None:
        """Stop the recorders once, only after ``aos`` started them.

        Every recording radio is told, resting or not, so none keeps recording. A
        failure is logged and alerted, never raised.
        """
        if not self._recording_sent or self._recording_stopped:
            return
        self._recording_stopped = True
        await self._set_recording(False, None)

    async def _set_recording(self, on: bool, devices: list[str] | None) -> None:
        try:
            await self.radios.set_recording(on, devices)
        except RadioError as err:
            self._failed(err)

    async def _configure_when_due(self) -> None:
        """Configure the unconfigured radios that are not resting after a failure."""
        self._unconfigure_reconnected()
        due = self._unconfigured - self._resting()
        if not due:
            return
        connections = {device: self.radios.connection(device) for device in due}
        failed: set[str] = set()
        try:
            await self.radios.configure(due)
        except RadioError as err:
            self._failed(err)
            failed = set(err.errors)
        for device in due - failed:
            self._connections[device] = connections[device]
        self._unconfigured -= due - failed

    def _unconfigure_reconnected(self) -> None:
        """Count a radio whose connection changed as unconfigured, with its dial unknown.

        A reconnected radio may come back on another frequency, so its next readback
        is not taken as a dial turn and its side is sent again once it is configured.
        """
        for device, connection in list(self._connections.items()):
            if self.radios.connection(device) == connection:
                continue
            _log.info("%s: connection changed; configuring it again", device)
            del self._connections[device]
            self._unconfigured.add(device)
            if device == self.radios.downlink:
                self.doppler.reset_readback(Side.DOWNLINK)
            if device == self.radios.uplink:
                self.doppler.reset_readback(Side.UPLINK)

    async def _read(self, side: Side) -> int | None:
        """Read a side's dial; None when it has no readable radio or the radio is unavailable."""
        device = self.radios.downlink if side is Side.DOWNLINK else self.radios.uplink
        if device is None or device in self._unavailable():
            return None
        try:
            if not self.radios.can_read(side):
                return None
            return await self.radios.read(side)
        except RadioError as err:
            self._failed(err)
            return None

    async def _tune(self, decision: TuneDecision) -> None:
        """Send a decision to every available radio and record what reached the radios.

        When the controller sends no downlink, the followers still get it after the
        operator turns the primary's dial, and a follower that missed a retune gets
        it once it is tried again.
        """
        unavailable = self._unavailable()
        failed_sides = await self._send(decision, unavailable)
        primary, uplink = self.radios.downlink, self.radios.uplink
        sent_down = decision.send_down and primary not in unavailable
        sent_up = decision.send_up and uplink not in unavailable
        self.doppler.sent(
            replace(
                decision,
                send_down=sent_down and Side.DOWNLINK not in failed_sides,
                send_up=sent_up and Side.UPLINK not in failed_sides,
            )
        )
        turned = decision.intent is Side.DOWNLINK or bool(self._behind - unavailable)
        if self._sends_down and not decision.send_down and turned:
            skip = unavailable | ({primary} if primary is not None else set())
            await self._send(replace(decision, send_down=True, send_up=False), skip)

    async def _send(self, decision: TuneDecision, skip: set[str]) -> frozenset[Side]:
        """Tune every radio not in ``skip``; return the sides whose primary radio failed."""
        failed: set[str] = set()
        failed_sides: frozenset[Side] = frozenset()
        try:
            await self.radios.tune(decision, skip=skip)
        except RadioError as err:
            self._failed(err)
            failed, failed_sides = set(err.errors), err.failed_sides
        if decision.send_down:
            self._behind = {f for f in self.radios.followers if f in skip | failed}
        return failed_sides

    def _resting(self) -> set[str]:
        """Radios whose retry interval after a failure has not yet passed."""
        now = self._monotonic()
        return {device for device, at in self._retry_at.items() if now < at}

    def _unavailable(self) -> set[str]:
        """Radios resting after a failure or not yet configured."""
        return self._resting() | self._unconfigured

    def _failed(self, err: RadioError) -> None:
        """Log each failed radio, rest it, and alert the first time it fails this pass."""
        retry_at = self._monotonic() + self._retry_seconds
        for device, cause in err.errors.items():
            reason = failure_text(device, cause)
            _log.warning("%s; retrying in %g s", reason, self._retry_seconds)
            self._retry_at[device] = retry_at
            if device not in self._alerted:
                self._alerted.add(device)
                self._alert(device, reason)
