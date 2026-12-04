"""Wire-level fakes of device protocols, listening on loopback only."""

import asyncio


class FakeRotctld:
    """Fake rotctld speaking the ``+`` extended protocol on an ephemeral loopback port.

    Attributes:
        replies: Reply text keyed by command without the leading ``+``. A command with no
            entry is answered ``RPRT -1``.
        received: Every request line received, with its newline stripped.
        silent: When true, requests are read but never answered.
        close_without_rprt: When true, the connection is closed on the first request.
    """

    def __init__(self, replies: dict[str, str] | None = None) -> None:
        self.replies = replies or {}
        self.received: list[bytes] = []
        self.silent = False
        self.close_without_rprt = False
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
            command = line.decode().strip().removeprefix("+")
            writer.write(self.replies.get(command, "RPRT -1\n").encode())
            await writer.drain()
