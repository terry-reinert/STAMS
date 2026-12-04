"""Wire-level fakes of device protocols, listening on loopback only."""

import asyncio
from collections.abc import Callable


class FakeHamlibDaemon:
    """Fake Hamlib daemon on an ephemeral loopback port, for the extended and plain protocols.

    A request with or without the leading ``+`` is looked up by its command text, and the
    reply text is sent exactly as given; nothing is appended. The plain ``\\chk_vfo`` is
    answered with a bare ``<chk_vfo>`` line unless ``replies`` says otherwise.

    Attributes:
        replies: Reply text keyed by command without any leading ``+``. A command with no
            entry is answered ``RPRT -1``.
        received: Every request line received as raw bytes, newline included.
        silent: When true, requests are read but never answered.
        close_without_rprt: When true, the connection is closed on the first request.
        close_after_reply: When true, the connection is closed after the first reply.
        stream_junk: When true, endless non-RPRT lines are sent in answer to a request.
        line_ending: Line terminator used in replies.
        accept_any_frequency: When true, an ``F`` request with no entry is answered
            ``RPRT 0``.
    """

    def __init__(self, replies: dict[str, str] | None = None, *, chk_vfo: int = 0) -> None:
        self.replies = {
            "\\chk_vfo": f"{chk_vfo}\n",
            **(replies or {}),
        }
        self.received: list[bytes] = []
        self.silent = False
        self.close_without_rprt = False
        self.close_after_reply = False
        self.stream_junk = False
        self.line_ending = "\n"
        self.accept_any_frequency = False
        self._server: asyncio.Server | None = None
        self._writers: list[asyncio.StreamWriter] = []

    @property
    def port(self) -> int:
        assert self._server is not None
        return self._server.sockets[0].getsockname()[1]

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)

    async def stop(self) -> None:
        for writer in self._writers:
            writer.close()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.append(writer)
        while line := await reader.readline():
            self.received.append(line)
            if self.close_without_rprt:
                writer.close()
                return
            if self.silent:
                continue
            if self.stream_junk:
                await self._stream_junk(writer)
                return
            command = line.decode().strip().removeprefix("+")
            unknown = "RPRT 0\n" if self._accepts(command) else "RPRT -1\n"
            reply = self.replies.get(command, unknown)
            writer.write(reply.replace("\n", self.line_ending).encode())
            await writer.drain()
            if self.close_after_reply:
                writer.close()
                return

    def _accepts(self, command: str) -> bool:
        return self.accept_any_frequency and command.startswith("F ")

    @staticmethod
    async def _stream_junk(writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                writer.write(b"Junk: 1\n")
                await writer.drain()
                await asyncio.sleep(0)
        except OSError:
            return


class FakeSerialPeer:
    """Fake GS-232 controller on an ephemeral loopback port, reached as ``socket://`` URLs.

    Commands are split on ``\\r``; each command including its ``\\r`` is recorded and answered
    from ``replies``.

    Attributes:
        replies: Reply bytes keyed by the exact command bytes, for example ``b"C2\\r"``.
        received: Every command received, in order.
        move_reply: Bytes sent in answer to any ``W`` command; empty means silence.
    """

    def __init__(self, replies: dict[bytes, bytes] | None = None) -> None:
        self.replies = replies or {}
        self.received: list[bytes] = []
        self.move_reply = b""
        self._arrived = asyncio.Event()
        self._server: asyncio.Server | None = None
        self._writers: list[asyncio.StreamWriter] = []

    @property
    def port(self) -> int:
        assert self._server is not None
        return self._server.sockets[0].getsockname()[1]

    @property
    def url(self) -> str:
        return f"socket://127.0.0.1:{self.port}"

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)

    async def stop(self) -> None:
        for writer in self._writers:
            writer.close()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.append(writer)
        try:
            while True:
                command = await reader.readuntil(b"\r")
                self.received.append(command)
                self._arrived.set()
                reply = self.replies.get(command, b"")
                if command.startswith(b"W"):
                    reply = self.move_reply
                if reply:
                    writer.write(reply)
                    await writer.drain()
        except asyncio.IncompleteReadError, ConnectionError:
            return

    async def wait_for_commands(self, count: int) -> None:
        """Wait until ``count`` commands have been received."""
        async with asyncio.timeout(2):
            while len(self.received) < count:
                self._arrived.clear()
                await self._arrived.wait()


class FakeCivRig:
    """Fake Icom rig on the CI-V bus, on an ephemeral loopback port reached as ``socket://``.

    Each request frame, read through its ``FD``, is recorded and answered. The listed
    transceive frames are sent before every reply, as a rig broadcasting its own changes
    would.

    Attributes:
        address: The rig's CI-V address.
        replies: Reply bytes keyed by the exact request frame. A ``19 00`` request with no
            entry is answered with ``address``; any other request with no entry with
            ``FB`` (OK).
        transceive: Frames sent before every reply.
        received: Every request frame received, in order.
        echo: When true, each request is written back before anything else, as a bus with
            an echoing adapter does.
        silent: When true, requests are recorded but never answered.
        stream_transceive: When true, the first request is never answered; the
            transceive frames are sent over and over instead, until the link closes.
        on_stream_frame: Called after each streamed transceive frame, so a test can move
            a fake clock in step with the frames.
        stream_limit: Streamed frames sent before the rig closes the link.
    """

    def __init__(
        self,
        address: int,
        *,
        replies: dict[bytes, bytes] | None = None,
        transceive: list[bytes] | None = None,
    ) -> None:
        self.address = address
        self.replies = replies or {}
        self.transceive = list(transceive or [])
        self.received: list[bytes] = []
        self.echo = False
        self.silent = False
        self.stream_transceive = False
        self.on_stream_frame: Callable[[], None] | None = None
        self.stream_limit = 1000
        self._server: asyncio.Server | None = None
        self._writers: list[asyncio.StreamWriter] = []

    @property
    def url(self) -> str:
        assert self._server is not None
        return f"socket://127.0.0.1:{self._server.sockets[0].getsockname()[1]}"

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)

    async def stop(self) -> None:
        for writer in self._writers:
            writer.close()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    def _default_reply(self, request: bytes) -> bytes:
        header = bytes((0xFE, 0xFE, 0xE0, self.address))
        if request[4:6] == b"\x19\x00":
            return header + bytes((0x19, 0x00, self.address, 0xFD))
        return header + b"\xfb\xfd"

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.append(writer)
        try:
            while True:
                request = await reader.readuntil(b"\xfd")
                self.received.append(request)
                if self.silent:
                    continue
                if self.stream_transceive:
                    await self._stream(writer)
                    return
                reply = self.replies.get(request, self._default_reply(request))
                prefix = request if self.echo else b""
                writer.write(prefix + b"".join(self.transceive) + reply)
                await writer.drain()
        except asyncio.IncompleteReadError, ConnectionError:
            return

    async def _stream(self, writer: asyncio.StreamWriter) -> None:
        try:
            for _ in range(self.stream_limit):
                writer.write(b"".join(self.transceive))
                await writer.drain()
                if self.on_stream_frame is not None:
                    self.on_stream_frame()
                await asyncio.sleep(0)
            writer.close()
        except OSError:
            return
