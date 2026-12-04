"""Wire-level fake of a KISS-over-TCP decoder, listening on loopback only."""

import asyncio
import contextlib
import struct
from datetime import datetime

from stams.telemetry.kiss import TIMESTAMP, encode


class FakeKissServer:
    """Fake decoder on an ephemeral loopback port that pushes bytes to every client.

    Attributes:
        connections: Number of clients that have connected so far.
    """

    def __init__(self) -> None:
        self.connections = 0
        self._server: asyncio.Server | None = None
        self._writers: list[asyncio.StreamWriter] = []
        self._reapers: set[asyncio.Task[None]] = set()
        self._arrived = asyncio.Event()

    @property
    def port(self) -> int:
        assert self._server is not None
        return self._server.sockets[0].getsockname()[1]

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", 0)

    async def stop(self) -> None:
        await self.disconnect_clients()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
        for reaper in self._reapers:
            reaper.cancel()
        await asyncio.gather(*self._reapers, return_exceptions=True)

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self._writers.append(writer)
        self._arrived.set()
        reaper = asyncio.ensure_future(self._reap(reader, writer))
        self._reapers.add(reaper)
        reaper.add_done_callback(self._reapers.discard)

    async def _reap(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Drop a client once it closes its side, so later sends never hit a dead peer."""
        try:
            while await reader.read(4096):
                pass
        except ConnectionError, OSError:
            pass
        finally:
            await self._drop(writer)

    async def _drop(self, writer: asyncio.StreamWriter) -> None:
        if writer in self._writers:
            self._writers.remove(writer)
        writer.close()
        with contextlib.suppress(ConnectionError, OSError):
            await writer.wait_closed()

    async def wait_for_clients(self, count: int) -> None:
        """Wait until ``count`` clients have connected."""
        async with asyncio.timeout(2):
            while self.connections < count:
                self._arrived.clear()
                await self._arrived.wait()

    async def send(self, data: bytes) -> None:
        """Write raw bytes to every connected client, dropping any that has gone away."""
        for writer in list(self._writers):
            if writer.is_closing():
                await self._drop(writer)
                continue
            try:
                writer.write(data)
                await writer.drain()
            except ConnectionError:
                await self._drop(writer)

    async def send_frame(self, payload: bytes, *, timestamp: datetime | None = None) -> None:
        """Send a data frame, preceded by a timestamp frame when ``timestamp`` is given."""
        if timestamp is not None:
            millis = round(timestamp.timestamp() * 1000)
            await self.send(encode(TIMESTAMP, struct.pack(">Q", millis)))
        await self.send(encode(0x00, payload))

    async def disconnect_clients(self) -> None:
        """Close every client connection."""
        writers, self._writers = self._writers, []
        for writer in writers:
            await self._drop(writer)
