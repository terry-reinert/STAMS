"""Telemetry source reading KISS frames from a decoder's TCP port."""

import asyncio
import logging
import struct
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime

from pydantic import BaseModel, Field

from stams.drivers.health import DeviceHealth, DeviceState
from stams.telemetry.base import RawFrame
from stams.telemetry.kiss import DATA, TIMESTAMP, KissDecoder, KissFrame

_LOG = logging.getLogger(__name__)
_COMMAND_MASK = 0x0F
_TIMESTAMP_BYTES = 8
_READ_BYTES = 4096


def _utc_now() -> datetime:
    return datetime.now(UTC)


class KissTcpSettings(BaseModel):
    """Settings for :class:`KissTcpSource`.

    Attributes:
        host: Decoder host.
        port: Decoder TCP port. gr-satellites serves KISS on 8100 by default and
            Direwolf on 8001.
        timeout_s: Timeout for connecting and for closing.
    """

    host: str = "127.0.0.1"
    port: int = Field(default=8100, ge=1, le=65535)
    timeout_s: float = Field(default=5.0, gt=0)


class KissTcpSource:
    """Frames from a KISS-over-TCP decoder.

    A timestamp frame of eight big-endian bytes, milliseconds since the Unix epoch,
    stamps the data frame that follows it. The port nibble of every command byte is
    ignored, and commands other than data and timestamp are skipped.
    """

    settings_model = KissTcpSettings

    def __init__(
        self,
        name: str,
        settings: BaseModel,
        *,
        now: Callable[[], datetime] = _utc_now,
    ) -> None:
        """Create the source; the connection opens in :meth:`connect`.

        Args:
            name: Source name from the station configuration.
            settings: A :class:`KissTcpSettings` instance.
            now: Clock used for frames that arrive without a decoder timestamp.

        Raises:
            TypeError: If ``settings`` is not a :class:`KissTcpSettings`.
        """
        if not isinstance(settings, KissTcpSettings):
            raise TypeError(f"{name}: expected KissTcpSettings, got {type(settings).__name__}")
        self.name = name
        self._settings = settings
        self._now = now
        self._decoder = KissDecoder()
        self._queue: deque[KissFrame] = deque()
        self._pending_timestamp: datetime | None = None
        self._frames = 0
        self._warned_dropped = False
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._health = DeviceHealth(state=DeviceState.DISCONNECTED)

    def health(self) -> DeviceHealth:
        """Return the cached connection state."""
        return self._health

    async def connect(self) -> None:
        """Open the TCP connection and forget input left from a previous one.

        Raises:
            OSError: If the decoder is unreachable.
            TimeoutError: If the connection is not made within the timeout.
        """
        await self._discard_writer()
        self._decoder.reset()
        self._queue.clear()
        self._pending_timestamp = None
        self._warned_dropped = False
        try:
            async with asyncio.timeout(self._settings.timeout_s):
                self._reader, self._writer = await asyncio.open_connection(
                    self._settings.host, self._settings.port
                )
        except (OSError, TimeoutError) as error:
            self._health = DeviceHealth(
                state=DeviceState.FAULTED, message=str(error) or type(error).__name__
            )
            raise
        self._health = DeviceHealth(state=DeviceState.CONNECTED, last_value=self._status_text())

    async def close(self) -> None:
        """Close the connection; safe to call when already closed."""
        await self._discard_writer()
        self._health = DeviceHealth(state=DeviceState.DISCONNECTED)

    async def read(self) -> RawFrame:
        """Return the next data frame, waiting for the decoder to send one.

        Raises:
            ConnectionError: If not connected, or the decoder closes the connection.
            OSError: If the connection fails.
        """
        reader = self._reader
        if reader is None:
            raise ConnectionError(f"{self.name}: not connected")
        while True:
            while self._queue:
                frame = self._frame_from(self._queue.popleft())
                if frame is not None:
                    return frame
            chunk = await reader.read(_READ_BYTES)
            if not chunk:
                raise ConnectionError(f"{self.name}: decoder closed the connection")
            dropped_before = self._decoder.dropped
            self._queue.extend(self._decoder.feed(chunk))
            if self._decoder.dropped != dropped_before:
                self._report_dropped()

    def _frame_from(self, frame: KissFrame) -> RawFrame | None:
        command = frame.command & _COMMAND_MASK
        if command == TIMESTAMP:
            self._remember_timestamp(frame.payload)
            return None
        if command != DATA:
            return None
        received_at = self._pending_timestamp or self._now()
        self._pending_timestamp = None
        self._frames += 1
        self._health = DeviceHealth(
            state=self._health.state, since=self._health.since, last_value=self._status_text()
        )
        return RawFrame(received_at=received_at, raw=frame.payload)

    def _remember_timestamp(self, payload: bytes) -> None:
        if len(payload) != _TIMESTAMP_BYTES:
            _LOG.debug("%s: ignoring a timestamp frame of %d bytes", self.name, len(payload))
            return
        (millis,) = struct.unpack(">Q", payload)
        try:
            self._pending_timestamp = datetime.fromtimestamp(millis / 1000, UTC)
        except OverflowError, OSError, ValueError:
            _LOG.debug("%s: ignoring an out-of-range timestamp %d", self.name, millis)

    def _report_dropped(self) -> None:
        total = self._decoder.dropped
        level = logging.DEBUG if self._warned_dropped else logging.WARNING
        self._warned_dropped = True
        _LOG.log(level, "%s: dropped a frame with an invalid escape (%d dropped)", self.name, total)
        self._health = DeviceHealth(
            state=self._health.state, since=self._health.since, last_value=self._status_text()
        )

    def _status_text(self) -> str | None:
        parts = []
        if self._frames:
            parts.append(f"{self._frames} frames")
        if self._decoder.dropped:
            parts.append(f"{self._decoder.dropped} dropped")
        return ", ".join(parts) or None

    async def _discard_writer(self) -> None:
        writer, self._reader, self._writer = self._writer, None, None
        if writer is None:
            return
        writer.close()
        try:
            async with asyncio.timeout(self._settings.timeout_s):
                await writer.wait_closed()
        except (OSError, TimeoutError) as error:
            _LOG.debug("%s: closing the connection failed: %r", self.name, error)
