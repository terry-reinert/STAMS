"""Tests for satellite-frame mapping and Doppler arithmetic."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from stams.catalog.models import Transponder
from stams.doppler.frames import (
    Passband,
    Side,
    doppler_factor,
    from_radio_downlink,
    from_radio_uplink,
    mode_for,
    to_radio_downlink,
    to_radio_uplink,
)
from stams.drivers.radio import Mode


def _transponder(
    uplink: tuple[int, int] | None, downlink: tuple[int, int] | None, *, inverting: bool = False
) -> Transponder:
    return Transponder(
        uuid="t",
        norad_id=1,
        description="test",
        kind="transponder",
        uplink_low_hz=uplink[0] if uplink else None,
        uplink_high_hz=uplink[1] if uplink else None,
        downlink_low_hz=downlink[0] if downlink else None,
        downlink_high_hz=downlink[1] if downlink else None,
        uplink_mode=None,
        downlink_mode=None,
        inverting=inverting,
        baud=None,
        subtone_hz=None,
        callsign=None,
        status="active",
        source="test",
    )


def test_non_inverting_uplink_follows_downlink_offset():
    pb = Passband(145_850_000, 436_795_000, False)
    assert pb.uplink_for(436_795_000) == 145_850_000
    assert pb.uplink_for(436_796_000) == 145_851_000


def test_inverting_uplink_mirrors_downlink():
    pb = Passband(432_150_000, 145_950_000, True)
    assert pb.uplink_for(145_960_000) == 432_140_000


@given(st.integers(145_925_000, 145_975_000))
def test_inverting_sum_is_constant(f_down):
    pb = Passband(432_150_000, 145_950_000, True)
    assert pb.uplink_for(f_down) + f_down == 432_150_000 + 145_950_000


@given(st.integers(145_925_000, 145_975_000), st.booleans())
def test_downlink_for_inverts_uplink_for(f_down, inverting):
    pb = Passband(432_150_000, 145_950_000, inverting)
    up = pb.uplink_for(f_down)
    assert up is not None
    assert pb.downlink_for(up) == f_down


def test_downlink_for_without_uplink_raises():
    with pytest.raises(ValueError, match="uplink"):
        Passband(None, 145_950_000, False).downlink_for(432_150_000)


def test_passband_from_beacon_has_no_uplink():
    pb = Passband.from_transponder(_transponder(None, (145_940_000, 145_960_000)))
    assert pb.up_center_hz is None
    assert pb.down_center_hz == 145_950_000
    assert pb.uplink_for(145_950_000) is None


def test_passband_from_transponder_uses_centres_and_inversion():
    t = _transponder((432_125_000, 432_175_000), (145_925_000, 145_975_000), inverting=True)
    assert Passband.from_transponder(t) == Passband(432_150_000, 145_950_000, True)


def test_passband_from_uplink_only_record_raises():
    with pytest.raises(ValueError, match="downlink"):
        Passband.from_transponder(_transponder((145_850_000, 145_850_000), None))


def test_factor_is_one_at_zero_range_rate():
    assert doppler_factor(0.0) == 1.0


def test_approaching_satellite_raises_received_downlink():
    assert to_radio_downlink(145_800_000, -7000.0) == 145_803_404


def test_receding_satellite_lowers_received_downlink():
    assert to_radio_downlink(145_800_000, 7000.0) < 145_800_000


def test_uplink_uses_inverse_factor():
    assert to_radio_uplink(435_000_000, -7000.0) == 434_989_843


def test_receding_satellite_raises_uplink():
    assert to_radio_uplink(435_000_000, 7000.0) > 435_000_000


@given(
    st.integers(100_000_000, 2_000_000_000),
    st.floats(-8000, 8000, allow_nan=False, allow_infinity=False),
)
def test_round_trips_within_one_hertz(f, rr):
    assert abs(from_radio_downlink(to_radio_downlink(f, rr), rr) - f) <= 1
    assert abs(from_radio_uplink(to_radio_uplink(f, rr), rr) - f) <= 1


def test_mode_table():
    assert mode_for("SSB", Side.UPLINK, True) is Mode.LSB
    assert mode_for("SSB", Side.DOWNLINK, True) is Mode.USB
    assert mode_for("SSB", Side.UPLINK, False) is Mode.USB
    assert mode_for("FM", Side.DOWNLINK, False) is Mode.FM
    assert mode_for("9k6 GMSK", Side.DOWNLINK, False) is Mode.DATA
    assert mode_for("unknown", Side.DOWNLINK, False) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("NFM", Mode.FM),
        ("wfm", Mode.FM),
        ("AM", Mode.AM),
        ("cw", Mode.CW),
        ("usb", Mode.USB),
        ("LSB", Mode.LSB),
        ("LoRa", Mode.DATA),
        ("lora", Mode.DATA),
        ("CW/USB", Mode.CW),
        ("1k2,AFSK", Mode.DATA),
        ("BPSK", Mode.DATA),
        ("APRS", Mode.DATA),
        ("", None),
        (None, None),
    ],
)
def test_mode_tokens(text, expected):
    assert mode_for(text, Side.DOWNLINK, False) is expected
