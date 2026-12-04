"""Tests for the CI-V frame codec."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from stams.drivers.civ import (
    CONTROLLER,
    MODE_BYTES,
    SUBCOMMAND_COMMANDS,
    Frame,
    build_frame,
    decode_frequency,
    encode_frequency,
    mode_from_byte,
    parse_frames,
)
from stams.drivers.radio import Mode

OK_FROM_RIG = bytes.fromhex("FEFEE07CFBFD")


def test_controller_address():
    assert CONTROLLER == 0xE0


def test_encode_frequency_is_bcd_least_significant_byte_first():
    assert encode_frequency(145_800_000) == bytes.fromhex("0000804501")
    assert encode_frequency(145_850_000) == bytes.fromhex("0000854501")
    assert encode_frequency(0) == bytes(5)


@pytest.mark.parametrize("hz", [-1, 10_000_000_000])
def test_encode_frequency_rejects_values_outside_ten_digits(hz):
    with pytest.raises(ValueError, match=str(hz)):
        encode_frequency(hz)


@given(st.integers(min_value=0, max_value=9_999_999_999))
def test_frequency_round_trip(hz):
    assert decode_frequency(encode_frequency(hz)) == hz


@pytest.mark.parametrize("data", [bytes.fromhex("00008045"), bytes.fromhex("000080450A")])
def test_decode_frequency_rejects_wrong_length_or_non_bcd(data):
    with pytest.raises(ValueError, match=data.hex()):
        decode_frequency(data)


def test_build_frame():
    assert build_frame(0x7C, b"\x07\xd1") == bytes.fromhex("FEFE7CE007D1FD")
    expected = bytes.fromhex("FEFE7CE0050000854501FD")
    assert build_frame(0x7C, b"\x05", encode_frequency(145_850_000)) == expected
    assert build_frame(CONTROLLER, b"\xfb", sender=0x7C) == OK_FROM_RIG


def test_parse_whole_frames():
    buffer = OK_FROM_RIG + bytes.fromhex("FEFEE07C030000804501FD")
    frames, remainder = parse_frames(buffer)
    assert frames == [
        Frame(to=0xE0, sender=0x7C, cmd=0xFB, sub=None, data=b""),
        Frame(to=0xE0, sender=0x7C, cmd=0x03, sub=None, data=bytes.fromhex("0000804501")),
    ]
    assert remainder == b""


def test_parse_split_frame_returns_the_partial_as_remainder():
    whole = bytes.fromhex("FEFEE07C030000804501FD")
    frames, remainder = parse_frames(whole[:6])
    assert frames == []
    assert remainder == whole[:6]
    frames, remainder = parse_frames(remainder + whole[6:])
    assert [f.data for f in frames] == [bytes.fromhex("0000804501")]
    assert remainder == b""


def test_parse_keeps_a_lone_trailing_preamble_byte():
    frames, remainder = parse_frames(OK_FROM_RIG + b"\xfe")
    assert len(frames) == 1
    assert remainder == b"\xfe"


def test_parse_drops_a_leading_partial_frame():
    buffer = bytes.fromhex("804501FD") + OK_FROM_RIG
    frames, remainder = parse_frames(buffer)
    assert frames == [Frame(to=0xE0, sender=0x7C, cmd=0xFB, sub=None, data=b"")]
    assert remainder == b""


def test_parse_drops_junk_without_a_preamble():
    assert parse_frames(bytes.fromhex("0102FD03")) == ([], b"")


def test_parse_drops_a_frame_with_a_collision_byte():
    buffer = bytes.fromhex("FEFEE07CFCFCFD") + OK_FROM_RIG
    frames, _ = parse_frames(buffer)
    assert [f.cmd for f in frames] == [0xFB]


def test_parse_drops_a_frame_cut_short_by_a_new_preamble():
    buffer = bytes.fromhex("FEFEE07C0300") + OK_FROM_RIG
    frames, _ = parse_frames(buffer)
    assert [f.cmd for f in frames] == [0xFB]


def test_parse_drops_a_frame_too_short_to_hold_a_command():
    frames, _ = parse_frames(bytes.fromhex("FEFEE07CFD") + OK_FROM_RIG)
    assert [f.cmd for f in frames] == [0xFB]


def test_parse_accepts_extra_preamble_bytes():
    frames, _ = parse_frames(b"\xfe" + OK_FROM_RIG)
    assert [f.cmd for f in frames] == [0xFB]


def test_subcommand_table():
    assert frozenset({0x07, 0x16, 0x1A, 0x1B, 0x1C}) == SUBCOMMAND_COMMANDS


@pytest.mark.parametrize(
    ("raw", "cmd", "sub", "data"),
    [
        ("FEFE7CE007D1FD", 0x07, 0xD1, ""),
        ("FEFE7CE0165A01FD", 0x16, 0x5A, "01"),
        ("FEFE7CE01A0601FD", 0x1A, 0x06, "01"),
        ("FEFE7CE01B00000670FD", 0x1B, 0x00, "000670"),
        ("FEFE7CE01C0001FD", 0x1C, 0x00, "01"),
        ("FEFEE07C19007CFD", 0x19, None, "007C"),
        ("FEFEE07C040501FD", 0x04, None, "0501"),
        ("FEFE7CE0060101FD", 0x06, None, "0101"),
        ("FEFEE07C07FD", 0x07, None, ""),
    ],
)
def test_parse_splits_the_subcommand_by_command(raw, cmd, sub, data):
    frames, _ = parse_frames(bytes.fromhex(raw))
    assert len(frames) == 1
    assert (frames[0].cmd, frames[0].sub, frames[0].data) == (cmd, sub, bytes.fromhex(data))


def test_mode_bytes():
    assert MODE_BYTES == {
        Mode.LSB: 0x00,
        Mode.USB: 0x01,
        Mode.AM: 0x02,
        Mode.CW: 0x03,
        Mode.FM: 0x05,
        Mode.CWR: 0x07,
        Mode.DATA: 0x01,
    }


@pytest.mark.parametrize(
    ("value", "mode"),
    [
        (0x00, Mode.LSB),
        (0x01, Mode.USB),
        (0x02, Mode.AM),
        (0x03, Mode.CW),
        (0x05, Mode.FM),
        (0x07, Mode.CWR),
        (0x04, None),
        (0x08, None),
        (0x17, None),
    ],
)
def test_mode_from_byte(value, mode):
    assert mode_from_byte(value) is mode
