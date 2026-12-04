from hypothesis import given
from hypothesis import strategies as st

from stams.telemetry.kiss import MAX_FRAME_BYTES, KissDecoder, KissFrame, encode


def test_encode_escapes_fend_and_fesc():
    assert encode(0x00, bytes([0xC0, 0xDB, 0x41])) == bytes(
        [0xC0, 0x00, 0xDB, 0xDC, 0xDB, 0xDD, 0x41, 0xC0]
    )


def test_decode_one_data_frame():
    assert KissDecoder().feed(encode(0, b"hello")) == [KissFrame(0, b"hello")]


def test_decode_unescapes():
    payload = bytes([0xC0, 0xDB])
    assert KissDecoder().feed(encode(0, payload)) == [KissFrame(0, payload)]


def test_leading_garbage_is_discarded():
    assert KissDecoder().feed(b"junk" + encode(0, b"x")) == [KissFrame(0, b"x")]


def test_consecutive_fends_yield_nothing():
    assert KissDecoder().feed(b"\xc0\xc0\xc0") == []


def test_empty_payload_frame_is_returned():
    assert KissDecoder().feed(b"\xc0\x09\xc0") == [KissFrame(0x09, b"")]


def test_invalid_escape_drops_the_frame_and_counts_it():
    decoder = KissDecoder()
    assert decoder.feed(b"\xc0\x00A\xdbZ\xc0") == []
    assert decoder.dropped == 1
    assert decoder.feed(encode(0, b"ok")) == [KissFrame(0, b"ok")]


def test_port_nibble_is_kept_in_command():
    assert KissDecoder().feed(encode(0x10, b"a")) == [KissFrame(0x10, b"a")]


def test_reset_forgets_partial_input():
    decoder = KissDecoder()
    assert decoder.feed(b"\xc0\x00AB") == []
    decoder.reset()
    assert decoder.feed(b"C\xc0") == []
    assert decoder.feed(encode(0, b"z")) == [KissFrame(0, b"z")]


def test_reset_forgets_a_pending_escape():
    decoder = KissDecoder()
    decoder.feed(b"\xc0\x00A\xdb")
    decoder.reset()
    assert decoder.feed(b"\xc0\x00\xdcB\xc0") == [KissFrame(0, b"\xdcB")]
    assert decoder.dropped == 0


def test_dropped_survives_reset():
    decoder = KissDecoder()
    decoder.feed(b"\xc0\x00A\xdbZ\xc0")
    decoder.reset()
    assert decoder.dropped == 1


def test_escape_followed_by_fend_counts_as_dropped_and_ends_the_frame():
    decoder = KissDecoder()
    assert decoder.feed(b"\xc0\x00A\xdb\xc0") == []
    assert decoder.dropped == 1
    assert decoder.feed(b"\x00B\xc0") == [KissFrame(0, b"B")]


def test_payload_of_exactly_the_maximum_decodes():
    payload = b"a" * MAX_FRAME_BYTES
    assert KissDecoder().feed(encode(0, payload)) == [KissFrame(0, payload)]


def test_payload_over_the_maximum_is_dropped_and_counted_once():
    decoder = KissDecoder()
    assert decoder.feed(encode(0, b"a" * (MAX_FRAME_BYTES + 1))) == []
    assert decoder.dropped == 1
    assert decoder.feed(encode(0, b"ok")) == [KissFrame(0, b"ok")]


def test_unterminated_frame_does_not_grow_without_limit():
    decoder = KissDecoder()
    decoder.feed(b"\xc0\x00" + b"a" * (MAX_FRAME_BYTES * 3))
    assert len(decoder._buffer) <= MAX_FRAME_BYTES + 1
    assert decoder.dropped == 1


@given(st.lists(st.binary(max_size=64), max_size=8), st.integers(min_value=1, max_value=20))
def test_feeding_in_pieces_equals_feeding_at_once(payloads, chunk):
    stream = b"".join(encode(0, p) for p in payloads)
    whole = KissDecoder().feed(stream)
    split = KissDecoder()
    pieces = [f for i in range(0, len(stream), chunk) for f in split.feed(stream[i : i + chunk])]
    assert whole == pieces == [KissFrame(0, p) for p in payloads]
