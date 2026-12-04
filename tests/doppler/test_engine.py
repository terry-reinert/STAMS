"""Tests for the Doppler controller: correction, retune threshold, and dial intent."""

from hypothesis import given
from hypothesis import strategies as st

from stams.config import DopplerConfig, MasterDial, RetuneThresholds, TuningMode
from stams.doppler.engine import Calibration, DopplerController, TuneDecision
from stams.doppler.frames import (
    Passband,
    Side,
    from_radio_downlink,
    from_radio_uplink,
    to_radio_downlink,
    to_radio_uplink,
)
from stams.drivers.radio import Mode

CFG = DopplerConfig()
FM = Passband(145_850_000, 436_795_000, False)
LINEAR = Passband(432_150_000, 145_950_000, True)
BEACON = Passband(None, 145_825_000, False)
RR = -7000.0
NO_CAL = Calibration()


def _fm(
    config: DopplerConfig = CFG, *, cal: Calibration = NO_CAL, threshold: int | None = None
) -> DopplerController:
    return DopplerController(
        FM,
        config,
        down_mode=Mode.FM,
        up_mode=Mode.FM,
        calibration=cal,
        retune_threshold_hz=threshold,
    )


def _first(ctl: DopplerController, rr: float = RR) -> TuneDecision:
    decision = ctl.tick(rr, down_readback=None, up_readback=None)
    ctl.sent(decision)
    return decision


def test_first_tick_sends_both_sides():
    ctl = DopplerController(FM, CFG, down_mode=Mode.FM, up_mode=Mode.FM)
    d = ctl.tick(-7000.0, down_readback=None, up_readback=None)
    assert (d.send_down, d.send_up) == (True, True)
    assert d.f_down_radio == to_radio_downlink(436_795_000, -7000.0)
    assert d.f_up_radio == to_radio_uplink(145_850_000, -7000.0)
    assert (d.f_down_sat, d.f_up_sat, d.intent) == (436_795_000, 145_850_000, None)


def test_nothing_counts_as_sent_until_the_caller_says_so():
    ctl = _fm()
    ctl.tick(RR, down_readback=None, up_readback=None)
    d = ctl.tick(RR, down_readback=None, up_readback=None)
    assert (d.send_down, d.send_up) == (True, True)


def test_small_change_within_fm_threshold_is_not_sent():
    ctl = _fm()
    first = _first(ctl, -7000.0)

    small = ctl.tick(-7050.0, down_readback=first.f_down_radio, up_readback=first.f_up_radio)
    assert first.f_up_radio is not None
    assert small.f_up_radio is not None
    assert 50 < small.f_down_radio - first.f_down_radio <= CFG.retune.fm_hz
    assert (small.send_down, small.send_up) == (False, False)
    assert small.intent is None
    ctl.sent(small)

    large = ctl.tick(-7700.0, down_readback=first.f_down_radio, up_readback=first.f_up_radio)
    assert large.f_up_radio is not None
    assert large.f_down_radio - first.f_down_radio > CFG.retune.fm_hz
    assert abs(large.f_up_radio - first.f_up_radio) <= CFG.retune.fm_hz
    assert (large.send_down, large.send_up) == (True, False)
    assert large.intent is None


def test_doppler_drift_is_not_intent():
    ctl = _fm()
    first = _first(ctl, -7000.0)
    drift = to_radio_downlink(436_795_000, -6000.0) - to_radio_downlink(436_795_000, -7000.0)
    assert abs(drift) > CFG.intent_threshold_hz

    d = ctl.tick(-6000.0, down_readback=first.f_down_radio + drift, up_readback=None)
    assert d.intent is None
    assert ctl.f_down_sat == 436_795_000
    assert d.f_down_sat == 436_795_000


def test_laggy_readback_is_not_intent():
    ctl = _fm()
    first = _first(ctl, -7000.0)
    second = ctl.tick(-5000.0, down_readback=first.f_down_radio, up_readback=None)
    assert second.send_down
    ctl.sent(second)

    d = ctl.tick(-5000.0, down_readback=first.f_down_radio, up_readback=None)
    assert abs(first.f_down_radio - second.f_down_radio) > CFG.intent_threshold_hz
    assert d.intent is None
    assert d.f_down_sat == 436_795_000


def test_dial_turn_moves_f_down_sat_and_retunes_uplink():
    ctl = _fm()
    first = _first(ctl)

    d = ctl.tick(RR, down_readback=first.f_down_radio + 1000, up_readback=first.f_up_radio)
    assert d.intent is Side.DOWNLINK
    assert d.f_down_sat == from_radio_downlink(first.f_down_radio + 1000, RR)
    assert d.f_down_sat == 436_796_000
    assert ctl.f_down_sat == 436_796_000
    assert d.f_up_sat == 145_851_000
    assert d.f_up_radio == to_radio_uplink(145_851_000, RR)
    assert d.send_up


def test_dial_turn_is_not_fought_and_not_reported_twice():
    ctl = _fm(DopplerConfig(retune=RetuneThresholds(fm_hz=5)))
    first = _first(ctl)
    turned = first.f_down_radio + 300

    d = ctl.tick(RR, down_readback=turned, up_readback=first.f_up_radio)
    assert d.intent is Side.DOWNLINK
    assert abs(d.f_down_radio - turned) <= 1
    assert not d.send_down
    ctl.sent(d)

    again = ctl.tick(RR, down_readback=turned, up_readback=d.f_up_radio)
    assert again.intent is None
    assert again.f_down_sat == d.f_down_sat


def test_readback_within_intent_threshold_is_not_intent():
    ctl = _fm()
    first = _first(ctl)
    limit = CFG.intent_threshold_hz

    inside = ctl.tick(RR, down_readback=first.f_down_radio + limit, up_readback=None)
    assert inside.intent is None
    outside = ctl.tick(RR, down_readback=first.f_down_radio + limit + 1, up_readback=None)
    assert outside.intent is Side.DOWNLINK


def test_none_readback_skips_intent():
    ctl = _fm(DopplerConfig(master_dial=MasterDial.BOTH))
    first = _first(ctl)
    d = ctl.tick(RR, down_readback=None, up_readback=None)
    assert d.intent is None
    assert d.f_down_sat == first.f_down_sat


def test_calibration_is_added_after_correction_and_removed_before_intent():
    cal = Calibration(down_hz=500, up_hz=-300)
    ctl = _fm(cal=cal)
    first = _first(ctl)
    assert first.f_down_radio == to_radio_downlink(436_795_000, RR) + 500
    assert first.f_up_radio == to_radio_uplink(145_850_000, RR) - 300

    d = ctl.tick(RR, down_readback=first.f_down_radio + 1000, up_readback=None)
    assert d.intent is Side.DOWNLINK
    assert d.f_down_sat == from_radio_downlink(first.f_down_radio + 1000 - 500, RR)
    assert d.f_down_sat == 436_796_000


def test_set_calibration_shifts_the_radio_frequencies():
    ctl = _fm()
    first = _first(ctl)
    ctl.set_calibration(Calibration(down_hz=2000, up_hz=1000))
    assert ctl.calibration == Calibration(down_hz=2000, up_hz=1000)

    d = ctl.tick(RR, down_readback=first.f_down_radio, up_readback=first.f_up_radio)
    assert d.intent is None
    assert d.f_down_radio == first.f_down_radio + 2000
    assert first.f_up_radio is not None
    assert d.f_up_radio == first.f_up_radio + 1000
    assert (d.send_down, d.send_up) == (True, True)


def test_set_dial_moves_the_satellite_frame_downlink():
    ctl = _fm()
    _first(ctl)
    ctl.set_dial(436_790_000)
    d = ctl.tick(RR, down_readback=None, up_readback=None)
    assert (d.f_down_sat, d.f_up_sat) == (436_790_000, 145_845_000)
    assert d.f_down_radio == to_radio_downlink(436_790_000, RR)
    assert (d.send_down, d.send_up) == (True, True)


def test_uplink_master_dial_uses_uplink_readback():
    config = DopplerConfig(master_dial=MasterDial.UPLINK)
    ctl = DopplerController(LINEAR, config, down_mode=Mode.USB, up_mode=Mode.LSB)
    first = _first(ctl)
    assert first.f_up_radio is not None

    ignored = ctl.tick(RR, down_readback=first.f_down_radio + 5000, up_readback=first.f_up_radio)
    assert ignored.intent is None
    assert ignored.f_down_sat == 145_950_000

    d = ctl.tick(RR, down_readback=first.f_down_radio, up_readback=first.f_up_radio + 1000)
    assert d.intent is Side.UPLINK
    expected_up = from_radio_uplink(first.f_up_radio + 1000, RR)
    assert d.f_down_sat == LINEAR.downlink_for(expected_up)
    assert d.f_down_sat == 145_949_000
    assert d.f_up_sat == 432_151_000
    assert d.send_down


def test_uplink_turn_removes_uplink_calibration():
    config = DopplerConfig(master_dial=MasterDial.UPLINK)
    cal = Calibration(down_hz=0, up_hz=700)
    ctl = DopplerController(LINEAR, config, down_mode=Mode.USB, up_mode=Mode.LSB, calibration=cal)
    first = _first(ctl)
    assert first.f_up_radio is not None

    d = ctl.tick(RR, down_readback=None, up_readback=first.f_up_radio + 1000)
    assert d.intent is Side.UPLINK
    up_sat = from_radio_uplink(first.f_up_radio + 1000 - 700, RR)
    assert d.f_down_sat == LINEAR.downlink_for(up_sat)


def test_both_master_dial_follows_the_larger_move():
    ctl = _fm(DopplerConfig(master_dial=MasterDial.BOTH))
    first = _first(ctl)
    assert first.f_up_radio is not None

    up = ctl.tick(RR, down_readback=first.f_down_radio + 100, up_readback=first.f_up_radio + 900)
    assert up.intent is Side.UPLINK
    assert up.f_up_sat == from_radio_uplink(first.f_up_radio + 900, RR)

    ctl2 = _fm(DopplerConfig(master_dial=MasterDial.BOTH))
    first2 = _first(ctl2)
    assert first2.f_up_radio is not None
    down = ctl2.tick(
        RR, down_readback=first2.f_down_radio + 900, up_readback=first2.f_up_radio + 100
    )
    assert down.intent is Side.DOWNLINK
    assert down.f_down_sat == from_radio_downlink(first2.f_down_radio + 900, RR)


def test_tuning_off_sends_nothing_but_tracks():
    ctl = _fm(DopplerConfig(tuning=TuningMode.OFF))
    for rr in (-7000.0, -3000.0, 0.0, 6500.0):
        d = ctl.tick(rr, down_readback=400_000_000, up_readback=150_000_000)
        ctl.sent(d)
        assert (d.send_down, d.send_up) == (False, False)
        assert d.intent is None
        assert d.f_down_sat == 436_795_000
        assert d.f_down_radio == to_radio_downlink(436_795_000, rr)
        assert d.f_up_radio == to_radio_uplink(145_850_000, rr)


def test_downlink_only_never_sends_uplink():
    ctl = _fm(DopplerConfig(tuning=TuningMode.DOWNLINK_ONLY))
    sends = []
    for rr in (-7000.0, -3000.0, 0.0, 6500.0):
        d = ctl.tick(rr, down_readback=None, up_readback=None)
        ctl.sent(d)
        sends.append((d.send_down, d.send_up))
    assert sends == [(True, False)] * 4


def test_downlink_only_still_detects_a_downlink_turn():
    ctl = _fm(DopplerConfig(tuning=TuningMode.DOWNLINK_ONLY))
    first = _first(ctl)
    d = ctl.tick(RR, down_readback=first.f_down_radio + 1000, up_readback=None)
    assert d.intent is Side.DOWNLINK
    assert d.f_up_sat == 145_851_000
    assert not d.send_up


def test_uplink_only_never_sends_downlink():
    ctl = _fm(DopplerConfig(tuning=TuningMode.UPLINK_ONLY))
    sends = []
    for rr in (-7000.0, -3000.0, 0.0, 6500.0):
        d = ctl.tick(rr, down_readback=None, up_readback=None)
        ctl.sent(d)
        sends.append((d.send_down, d.send_up))
    assert sends == [(False, True)] * 4


def test_reset_readback_ignores_a_moved_dial_and_forces_a_send():
    ctl = _fm()
    first = _first(ctl)

    ctl.reset_readback(Side.DOWNLINK)
    d = ctl.tick(RR, down_readback=first.f_down_radio + 50_000, up_readback=first.f_up_radio)
    assert d.intent is None
    assert d.f_down_sat == 436_795_000
    assert d.f_down_radio == first.f_down_radio
    assert (d.send_down, d.send_up) == (True, False)


def test_reset_readback_on_the_uplink_forces_an_uplink_send():
    ctl = _fm(DopplerConfig(master_dial=MasterDial.BOTH))
    first = _first(ctl)
    assert first.f_up_radio is not None

    ctl.reset_readback(Side.UPLINK)
    d = ctl.tick(RR, down_readback=first.f_down_radio, up_readback=first.f_up_radio + 50_000)
    assert d.intent is None
    assert d.f_down_sat == 436_795_000
    assert (d.send_down, d.send_up) == (False, True)


def test_reset_readback_on_a_hand_tuned_side_seeds_from_the_next_readback():
    ctl = _fm(DopplerConfig(tuning=TuningMode.UPLINK_ONLY))
    hand = to_radio_downlink(436_795_000, RR)
    ctl.sent(ctl.tick(RR, down_readback=hand, up_readback=None))

    ctl.reset_readback(Side.DOWNLINK)
    moved = ctl.tick(RR, down_readback=hand + 5000, up_readback=None)
    ctl.sent(moved)
    assert moved.intent is None
    assert not moved.send_down
    assert moved.f_down_sat == 436_795_000

    d = ctl.tick(RR, down_readback=hand + 8000, up_readback=None)
    assert d.intent is Side.DOWNLINK
    assert d.f_down_sat == from_radio_downlink(hand + 8000, RR)


def test_uplink_only_follows_a_hand_tuned_downlink():
    ctl = _fm(DopplerConfig(tuning=TuningMode.UPLINK_ONLY))
    hand = to_radio_downlink(436_795_000, RR)
    first = ctl.tick(RR, down_readback=hand, up_readback=None)
    ctl.sent(first)
    assert first.intent is None
    assert not first.send_down

    still = ctl.tick(RR, down_readback=hand, up_readback=None)
    ctl.sent(still)
    assert still.intent is None

    d = ctl.tick(RR, down_readback=hand + 5000, up_readback=None)
    assert d.intent is Side.DOWNLINK
    assert d.f_down_sat == from_radio_downlink(hand + 5000, RR)
    assert d.f_down_sat != 436_795_000
    assert d.send_up
    assert not d.send_down


def test_downlink_only_follows_a_hand_tuned_uplink():
    config = DopplerConfig(tuning=TuningMode.DOWNLINK_ONLY, master_dial=MasterDial.UPLINK)
    ctl = DopplerController(LINEAR, config, down_mode=Mode.USB, up_mode=Mode.LSB)
    hand = to_radio_uplink(432_150_000, RR)
    first = ctl.tick(RR, down_readback=None, up_readback=hand)
    ctl.sent(first)
    assert first.intent is None
    assert not first.send_up

    d = ctl.tick(RR, down_readback=None, up_readback=hand + 1000)
    assert d.intent is Side.UPLINK
    assert d.f_down_sat == LINEAR.downlink_for(from_radio_uplink(hand + 1000, RR))
    assert d.f_down_sat == 145_949_000
    assert d.send_down
    assert not d.send_up


def test_an_error_equal_to_the_threshold_is_not_sent():
    ctl = _fm()
    first = _first(ctl)
    limit = CFG.retune.fm_hz
    ctl.set_calibration(Calibration(down_hz=limit))
    at_limit = ctl.tick(RR, down_readback=None, up_readback=None)
    assert at_limit.f_down_radio - first.f_down_radio == limit
    assert not at_limit.send_down
    ctl.set_calibration(Calibration(down_hz=limit + 1))
    assert ctl.tick(RR, down_readback=None, up_readback=None).send_down


def test_transponder_threshold_overrides_mode_group():
    ctl = _fm(threshold=30)
    first = _first(ctl, -7000.0)
    d = ctl.tick(-7050.0, down_readback=first.f_down_radio, up_readback=first.f_up_radio)
    assert first.f_up_radio is not None
    assert d.f_up_radio is not None
    assert 30 < d.f_down_radio - first.f_down_radio <= CFG.retune.fm_hz
    assert abs(d.f_up_radio - first.f_up_radio) <= 30
    assert (d.send_down, d.send_up) == (True, False)


def test_unknown_mode_uses_ssb_threshold():
    ctl = DopplerController(FM, CFG, down_mode=None, up_mode=Mode.FM)
    first = _first(ctl, -7000.0)
    d = ctl.tick(-7050.0, down_readback=None, up_readback=None)
    assert d.f_down_radio - first.f_down_radio > CFG.retune.ssb_hz
    assert d.send_down
    assert not d.send_up


def test_beacon_has_no_uplink():
    ctl = DopplerController(
        BEACON, DopplerConfig(master_dial=MasterDial.BOTH), down_mode=Mode.CW, up_mode=None
    )
    d = _first(ctl)
    assert (d.f_up_sat, d.f_up_radio, d.send_up) == (None, None, False)
    assert d.send_down
    again = ctl.tick(RR, down_readback=d.f_down_radio, up_readback=123)
    assert again.intent is None
    assert again.f_up_radio is None


@given(
    st.lists(
        st.floats(-8000, 8000, allow_nan=False, allow_infinity=False), min_size=3, max_size=60
    ),
    st.sampled_from(TuningMode),
)
def test_pure_doppler_motion_never_triggers_intent(rates, tuning):
    ctl = _fm(DopplerConfig(tuning=tuning, master_dial=MasterDial.BOTH))
    first = _first(ctl, rates[0])
    assert first.f_up_radio is not None
    last_down, last_up, last_rr = first.f_down_radio, first.f_up_radio, rates[0]
    for rr in rates[1:]:
        down_shift = to_radio_downlink(436_795_000, rr) - to_radio_downlink(436_795_000, last_rr)
        up_shift = to_radio_uplink(145_850_000, rr) - to_radio_uplink(145_850_000, last_rr)
        down_readback = last_down + down_shift if first.send_down else last_down
        up_readback = last_up + up_shift if first.send_up else last_up
        d = ctl.tick(rr, down_readback=down_readback, up_readback=up_readback)
        assert d.intent is None
        assert d.f_down_sat == 436_795_000
        ctl.sent(d)
        if d.send_down:
            last_down = d.f_down_radio
        if d.send_up and d.f_up_radio is not None:
            last_up = d.f_up_radio
        last_rr = rr
