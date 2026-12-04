"""Icom CI-V frame codec: frame building and parsing, BCD frequencies, mode bytes. No I/O.

A frame is ``FE FE <to> <from> <cmd> [sub] [data...] FD``. Whether the byte after
``cmd`` is a sub-command depends on the command: ``SUBCOMMAND_COMMANDS`` lists the
commands this codec splits one off for (``07`` VFO select, ``16`` function settings,
``1A`` extended settings, ``1B`` tone settings, ``1C`` transmit control). Every other
command, ``03``, ``04``, ``05``, ``06``, and ``19`` among them, and the ``FB`` (OK) and
``FA`` (NG) replies, carries its bytes as data.
"""

from dataclasses import dataclass

from stams.drivers.radio import Mode

CONTROLLER = 0xE0
PREAMBLE = b"\xfe\xfe"
PREAMBLE_BYTE = 0xFE
END_BYTE = 0xFD
COLLISION_BYTE = 0xFC
OK = 0xFB
NG = 0xFA
FREQUENCY_BYTES = 5
SUBCOMMAND_COMMANDS = frozenset({0x07, 0x16, 0x1A, 0x1B, 0x1C})
_MAX_HZ = 10 ** (2 * FREQUENCY_BYTES) - 1
_HEADER_BYTES = 3

MODE_BYTES: dict[Mode, int] = {
    Mode.LSB: 0x00,
    Mode.USB: 0x01,
    Mode.AM: 0x02,
    Mode.CW: 0x03,
    Mode.FM: 0x05,
    Mode.CWR: 0x07,
    Mode.DATA: 0x01,
}
_MODES_FROM_BYTE = {value: mode for mode, value in MODE_BYTES.items() if mode is not Mode.DATA}


@dataclass(frozen=True)
class Frame:
    """One parsed CI-V frame.

    Attributes:
        to: Destination address.
        sender: Source address.
        cmd: Command byte, or ``FB``/``FA`` for an OK or NG reply.
        sub: Sub-command byte for the commands in ``SUBCOMMAND_COMMANDS``, else ``None``.
        data: Bytes after the command and any sub-command.
    """

    to: int
    sender: int
    cmd: int
    sub: int | None
    data: bytes


def encode_frequency(hz: int) -> bytes:
    """Encode a frequency as five BCD bytes, least significant byte first.

    Each byte holds two decimal digits, so 145_800_000 Hz becomes ``00 00 80 45 01``.

    Args:
        hz: Frequency in hertz, 0 to 9_999_999_999.

    Returns:
        The five data bytes.

    Raises:
        ValueError: If ``hz`` does not fit in ten decimal digits.
    """
    if not 0 <= hz <= _MAX_HZ:
        raise ValueError(f"frequency {hz} Hz does not fit in {2 * FREQUENCY_BYTES} BCD digits")
    digits = f"{hz:0{2 * FREQUENCY_BYTES}d}"
    pairs = [digits[i : i + 2] for i in range(0, len(digits), 2)]
    return bytes(int(pair, 16) for pair in reversed(pairs))


def decode_frequency(data: bytes) -> int:
    """Decode five BCD bytes, least significant byte first, into hertz.

    Args:
        data: The five data bytes of a frequency reply.

    Returns:
        Frequency in hertz.

    Raises:
        ValueError: If ``data`` is not five bytes of BCD digits.
    """
    digits = "".join(f"{byte:02x}" for byte in reversed(data))
    if len(data) != FREQUENCY_BYTES or not digits.isdigit():
        raise ValueError(f"not a {FREQUENCY_BYTES}-byte BCD frequency: {data.hex()}")
    return int(digits)


def build_frame(to: int, cmd: bytes, data: bytes = b"", *, sender: int = CONTROLLER) -> bytes:
    """Build a frame from the command bytes (command and any sub-command) and data.

    Args:
        to: Destination address.
        cmd: Command byte followed by any sub-command byte.
        data: Data bytes.
        sender: Source address; the controller by default.

    Returns:
        The frame, preamble and end byte included.
    """
    return PREAMBLE + bytes((to, sender)) + cmd + data + bytes((END_BYTE,))


def _decode_body(body: bytes) -> Frame | None:
    if len(body) < _HEADER_BYTES or COLLISION_BYTE in body:
        return None
    to, sender, cmd = body[:_HEADER_BYTES]
    rest = body[_HEADER_BYTES:]
    if cmd in SUBCOMMAND_COMMANDS and rest:
        return Frame(to=to, sender=sender, cmd=cmd, sub=rest[0], data=rest[1:])
    return Frame(to=to, sender=sender, cmd=cmd, sub=None, data=rest)


def parse_frames(buffer: bytes) -> tuple[list[Frame], bytes]:
    """Split received bytes into complete frames and an unfinished remainder.

    Bytes before a preamble are dropped, so a frame whose start was missed is lost. A
    frame holding the collision byte ``FC``, or cut short by a new preamble, is dropped.
    Extra ``FE`` bytes before a frame are accepted.

    Args:
        buffer: Bytes read from the bus, starting with any earlier remainder.

    Returns:
        The complete frames in order, and the bytes of a trailing partial frame to
        prepend to the next read.
    """
    frames: list[Frame] = []
    position = 0
    while (start := buffer.find(PREAMBLE, position)) >= 0:
        body_start = start + len(PREAMBLE)
        while body_start < len(buffer) and buffer[body_start] == PREAMBLE_BYTE:
            body_start += 1
        end = buffer.find(END_BYTE, body_start)
        if end < 0:
            return frames, buffer[start:]
        body = buffer[body_start:end]
        if PREAMBLE_BYTE in body:
            position = body_start + body.index(PREAMBLE_BYTE)
            continue
        position = end + 1
        frame = _decode_body(body)
        if frame is not None:
            frames.append(frame)
    tail = buffer[position:]
    return frames, b"\xfe" if tail.endswith(b"\xfe") else b""


def mode_from_byte(value: int) -> Mode | None:
    """Return the mode a mode byte stands for, or ``None`` when STAMS has no equivalent.

    ``01`` reads as USB: the data mode flag is a separate setting, so DATA is never
    returned.

    Args:
        value: Mode byte from a ``04`` reply.

    Returns:
        The mode, or ``None``.
    """
    return _MODES_FROM_BYTE.get(value)
