"""KISS framing: the byte-stuffed frames decoders such as gr-satellites and Direwolf emit."""

from dataclasses import dataclass

FEND = 0xC0
FESC = 0xDB
TFEND = 0xDC
TFESC = 0xDD
DATA = 0x00
TIMESTAMP = 0x09
MAX_FRAME_BYTES = 65536

_UNESCAPED = {TFEND: FEND, TFESC: FESC}
_ESCAPED = {FEND: bytes((FESC, TFEND)), FESC: bytes((FESC, TFESC))}


@dataclass(frozen=True)
class KissFrame:
    """One decoded KISS frame.

    Attributes:
        command: The whole command byte, port nibble included.
        payload: The unescaped bytes after the command byte.
    """

    command: int
    payload: bytes


def encode(command: int, payload: bytes) -> bytes:
    """Return ``FEND``, the command byte, the escaped payload, and ``FEND``."""
    body = bytes((command,)) + payload
    escaped = b"".join(_ESCAPED.get(byte, bytes((byte,))) for byte in body)
    return bytes((FEND,)) + escaped + bytes((FEND,))


class KissDecoder:
    """Incremental decoder: feed it bytes in any split and collect complete frames.

    Attributes:
        dropped: Frames discarded for an invalid escape, meaning ``FESC`` followed by
            anything but ``TFEND`` or ``TFESC``, or for a payload over ``MAX_FRAME_BYTES``.
    """

    def __init__(self) -> None:
        """Create a decoder with no partial input."""
        self.dropped = 0
        self.reset()

    def reset(self) -> None:
        """Forget partial input, as after a reconnect."""
        self._in_frame = False
        self._escaping = False
        self._dropping = False
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[KissFrame]:
        """Consume ``data`` and return the frames it completes, in order."""
        frames: list[KissFrame] = []
        for byte in data:
            self._byte(byte, frames)
        return frames

    def _byte(self, byte: int, out: list[KissFrame]) -> None:
        if self._escaping:
            self._escaping = False
            if byte in _UNESCAPED:
                self._append(_UNESCAPED[byte])
                return
            self._dropping = True
            self.dropped += 1
        if byte == FEND:
            self._end_frame(out)
        elif not self._in_frame or self._dropping:
            return
        elif byte == FESC:
            self._escaping = True
        else:
            self._append(byte)

    def _append(self, byte: int) -> None:
        if len(self._buffer) > MAX_FRAME_BYTES:
            self._dropping = True
            self.dropped += 1
            self._buffer = bytearray()
            return
        self._buffer.append(byte)

    def _end_frame(self, out: list[KissFrame]) -> None:
        if self._in_frame and not self._dropping and self._buffer:
            out.append(KissFrame(self._buffer[0], bytes(self._buffer[1:])))
        self._in_frame = True
        self._dropping = False
        self._buffer = bytearray()
