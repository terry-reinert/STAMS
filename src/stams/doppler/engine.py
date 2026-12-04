"""Doppler controller: turns range rate and radio readbacks into tuning decisions.

The controller keeps the satellite-frame downlink the operator is listening to and,
each tick, works out the radio frequencies for both sides of the link, whether each
side has drifted far enough from what the radio was last set to that it should be
retuned, and whether the operator has turned a dial since the last tick.
"""

from collections.abc import Callable
from dataclasses import dataclass

from stams.config import DopplerConfig, MasterDial, TuningMode
from stams.doppler.frames import (
    Passband,
    Side,
    from_radio_downlink,
    from_radio_uplink,
    to_radio_downlink,
    to_radio_uplink,
)
from stams.drivers.radio import Mode

type _ToRadio = Callable[[int, float], int]


@dataclass(frozen=True)
class Calibration:
    """Fixed radio offsets added after Doppler correction.

    Attributes:
        down_hz: Offset in hertz added to the receive frequency.
        up_hz: Offset in hertz added to the transmit frequency.
    """

    down_hz: int = 0
    up_hz: int = 0


_NO_CALIBRATION = Calibration()


@dataclass(frozen=True)
class TuneDecision:
    """What one controller tick decided.

    Attributes:
        f_down_sat: Satellite-frame downlink in hertz.
        f_up_sat: Satellite-frame uplink in hertz, None when the passband has no uplink.
        f_down_radio: Receive frequency in hertz, calibration included.
        f_up_radio: Transmit frequency in hertz, calibration included, or None.
        send_down: True when the receive frequency should be written to the radio.
        send_up: True when the transmit frequency should be written to the radio.
        intent: The side whose dial the operator turned this tick, or None.
    """

    f_down_sat: int
    f_up_sat: int | None
    f_down_radio: int
    f_up_radio: int | None
    send_down: bool
    send_up: bool
    intent: Side | None


@dataclass
class _Link:
    """Radio frequencies known for one side: the latest and the one before it."""

    current: int | None = None
    previous: int | None = None

    def record(self, value: int) -> None:
        self.previous, self.current = self.current, value

    def seed(self, readback: int | None) -> None:
        """Take a readback as the known radio frequency when none is known yet."""
        if self.current is None and readback is not None:
            self.current = readback

    def dial_move(self, readback: int | None, drift: int, threshold: int) -> int:
        """Return the distance from a readback to the nearest expected value, or 0 within threshold.

        The expected values are the latest frequency, that frequency moved by the
        Doppler drift since the last tick, and the frequency before it, which a
        readback one tick behind still reports.
        """
        if readback is None or self.current is None:
            return 0
        expected = [self.current, self.current + drift]
        if self.previous is not None:
            expected.append(self.previous)
        move = min(abs(readback - value) for value in expected)
        return move if move > threshold else 0


def _needs_send(link: _Link, value: int, threshold: int) -> bool:
    return link.current is None or abs(value - link.current) > threshold


class DopplerController:
    """Stateful Doppler correction for one transponder over one pass.

    The caller ticks the controller with the current range rate and whatever
    frequencies the radios report, writes the frequencies flagged for sending, and
    then calls ``sent`` with the decision so the controller knows what the radios
    were set to.

    Attributes:
        f_down_sat: Satellite-frame downlink in hertz, starting at the passband centre.
        calibration: Radio offsets added after correction.
    """

    def __init__(  # noqa: PLR0913 - keyword-only mode, calibration, and threshold
        self,
        passband: Passband,
        config: DopplerConfig,
        *,
        down_mode: Mode | None,
        up_mode: Mode | None,
        calibration: Calibration = _NO_CALIBRATION,
        retune_threshold_hz: int | None = None,
    ) -> None:
        """Create a controller tuned to the passband centre.

        Args:
            passband: Transponder centres in the satellite frame.
            config: Doppler settings.
            down_mode: Receive mode, which picks the downlink retune threshold.
            up_mode: Transmit mode, which picks the uplink retune threshold.
            calibration: Radio offsets added after correction.
            retune_threshold_hz: Per-transponder retune threshold overriding the mode
                group thresholds on both sides.
        """
        self.f_down_sat = passband.down_center_hz
        self.calibration = calibration
        self._passband = passband
        self._config = config
        self._down_threshold = _retune_threshold(config, down_mode, retune_threshold_hz)
        self._up_threshold = _retune_threshold(config, up_mode, retune_threshold_hz)
        self._down = _Link()
        self._up = _Link()
        self._last_rr: float | None = None

    def set_dial(self, f_down_sat: int) -> None:
        """Move the satellite-frame downlink to a frequency the operator chose.

        Args:
            f_down_sat: New satellite-frame downlink in hertz.
        """
        self.f_down_sat = f_down_sat

    def set_calibration(self, calibration: Calibration) -> None:
        """Replace the radio offsets used from the next tick on.

        Args:
            calibration: New radio offsets.
        """
        self.calibration = calibration

    def reset_readback(self, side: Side) -> None:
        """Forget what a side's radio was set to, as after it reconnects.

        The side's next readback is not taken as a dial turn. A side the tuning mode
        sends is sent on the next tick; a side it never sends takes its next readback
        as its known frequency.

        Args:
            side: The side whose radio frequency is no longer known.
        """
        if side is Side.DOWNLINK:
            self._down = _Link()
        else:
            self._up = _Link()

    def tick(
        self, range_rate_m_s: float, *, down_readback: int | None, up_readback: int | None
    ) -> TuneDecision:
        """Work out this tick's tuning from the range rate and the radios' readbacks.

        Args:
            range_rate_m_s: Range rate in metres per second, positive when receding.
            down_readback: Frequency the receiver reports, or None if unknown.
            up_readback: Frequency the transmitter reports, or None if unknown.

        Returns:
            The satellite-frame and radio frequencies, which sides to send, and the
            side the operator turned, if any.
        """
        intent = self._follow_dial(range_rate_m_s, down_readback, up_readback)
        self._last_rr = range_rate_m_s
        f_up_sat = self._passband.uplink_for(self.f_down_sat)
        f_down_radio = to_radio_downlink(self.f_down_sat, range_rate_m_s) + self.calibration.down_hz
        f_up_radio = None
        send_up = False
        if f_up_sat is not None:
            f_up_radio = to_radio_uplink(f_up_sat, range_rate_m_s) + self.calibration.up_hz
            send_up = self._config.tuning.sends_up and _needs_send(
                self._up, f_up_radio, self._up_threshold
            )
        send_down = self._config.tuning.sends_down and _needs_send(
            self._down, f_down_radio, self._down_threshold
        )
        return TuneDecision(
            f_down_sat=self.f_down_sat,
            f_up_sat=f_up_sat,
            f_down_radio=f_down_radio,
            f_up_radio=f_up_radio,
            send_down=send_down,
            send_up=send_up,
            intent=intent,
        )

    def sent(self, decision: TuneDecision) -> None:
        """Record the frequencies the caller wrote to the radios.

        Only the sides flagged for sending are recorded.

        Args:
            decision: The decision whose flagged frequencies were written.
        """
        if decision.send_down:
            self._down.record(decision.f_down_radio)
        if decision.send_up and decision.f_up_radio is not None:
            self._up.record(decision.f_up_radio)

    def _follow_dial(
        self, range_rate_m_s: float, down_readback: int | None, up_readback: int | None
    ) -> Side | None:
        """Detect a dial turn, move ``f_down_sat`` to follow it, and return its side.

        A side's readback becomes that side's known radio frequency, so a turn is
        reported once and is not written back to the radio that reported it. A side
        the tuning mode never sends takes its first readback as its known frequency,
        so turns on a hand-tuned radio are still followed.
        """
        if self._config.tuning is TuningMode.OFF:
            return None
        if not self._config.tuning.sends_down:
            self._down.seed(down_readback)
        if not self._config.tuning.sends_up:
            self._up.seed(up_readback)
        side = self._turned_side(range_rate_m_s, down_readback, up_readback)
        if side is Side.DOWNLINK and down_readback is not None:
            radio = down_readback - self.calibration.down_hz
            self.f_down_sat = from_radio_downlink(radio, range_rate_m_s)
            self._down.record(down_readback)
        elif side is Side.UPLINK and up_readback is not None:
            radio = up_readback - self.calibration.up_hz
            self.f_down_sat = self._passband.downlink_for(from_radio_uplink(radio, range_rate_m_s))
            self._up.record(up_readback)
        return side

    def _turned_side(
        self, range_rate_m_s: float, down_readback: int | None, up_readback: int | None
    ) -> Side | None:
        """Return the side the master dial setting lets drive, that moved the most."""
        last_rr = self._last_rr
        if last_rr is None:
            return None
        threshold = self._config.intent_threshold_hz
        moves: dict[Side, int] = {}
        if self._config.master_dial is not MasterDial.UPLINK:
            drift = _drift(to_radio_downlink, self.f_down_sat, range_rate_m_s, last_rr)
            moves[Side.DOWNLINK] = self._down.dial_move(down_readback, drift, threshold)
        f_up_sat = self._passband.uplink_for(self.f_down_sat)
        if self._config.master_dial is not MasterDial.DOWNLINK and f_up_sat is not None:
            drift = _drift(to_radio_uplink, f_up_sat, range_rate_m_s, last_rr)
            moves[Side.UPLINK] = self._up.dial_move(up_readback, drift, threshold)
        if not moves:
            return None
        side = max(moves, key=moves.__getitem__)
        return side if moves[side] > 0 else None


def _drift(to_radio: _ToRadio, f_sat_hz: int, range_rate_m_s: float, last_rr: float) -> int:
    return to_radio(f_sat_hz, range_rate_m_s) - to_radio(f_sat_hz, last_rr)


def _retune_threshold(config: DopplerConfig, mode: Mode | None, override: int | None) -> int:
    if override is not None:
        return override
    if mode is None:
        return config.retune.ssb_hz
    return config.retune.for_mode(mode)
