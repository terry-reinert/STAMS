"""Line client for a Hamlib control daemon, in the ``+`` extended or the plain protocol."""

import asyncio
import re

from stams.drivers.errors import CommandRejected

_RPRT = re.compile(r"RPRT (-?\d+)")
_UNSUPPORTED = frozenset({-4, -11})
_LINK_ERRORS = frozenset({-5, -6, -8, -13, -14})


class HamlibClient:
    """One TCP connection to a Hamlib daemon, issuing one request at a time."""

    def __init__(self, name: str, host: str, port: int, timeout_s: float) -> None:
        """Store the endpoint; no I/O happens until :meth:`connect`.

        Args:
            name: Device name used in error messages.
            host: Daemon host.
            port: Daemon TCP port.
            timeout_s: Timeout applied to connect, close, and every line read or write.
        """
        self._name = name
        self._host = host
        self._port = port
        self._timeout_s = timeout_s
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None

    async def connect(self) -> None:
        """Open the TCP connection.

        Raises:
            OSError: If the daemon is unreachable.
            TimeoutError: If the connection is not made within the timeout.
        """
        await self.close()
        async with asyncio.timeout(self._timeout_s):
            self._reader, self._writer = await asyncio.open_connection(self._host, self._port)

    async def close(self) -> None:
        """Close the connection; safe to call when already closed."""
        writer, self._reader, self._writer = self._writer, None, None
        if writer is None:
            return
        writer.close()
        try:
            async with asyncio.timeout(self._timeout_s):
                await writer.wait_closed()
        except OSError:
            pass  # the link is being discarded; a failed goodbye changes nothing

    async def request(self, command: str) -> dict[str, str]:
        """Send ``+<command>`` and return the reply's ``Key: value`` pairs.

        Args:
            command: Command and arguments without the leading ``+``, such as ``P 10.0 5.0``.

        Returns:
            Every ``Key: value`` line of the reply. The echoed command header is a line like
            any other, so it appears as a key too.

        Raises:
            ConnectionError: If not connected, or the peer closes before ``RPRT``.
            TimeoutError: If the whole exchange takes longer than the timeout.
            NotImplementedError: If the daemon reports the command unsupported.
            OSError: If the daemon reports a link error.
            CommandRejected: For any other non-zero ``RPRT`` code.
        """
        if self._reader is None or self._writer is None:
            raise ConnectionError(f"{self._name}: not connected")
        async with asyncio.timeout(self._timeout_s):
            self._writer.write(f"+{command}\n".encode())
            await self._writer.drain()
            lines: list[str] = []
            while True:
                line = await self._read_line(self._reader)
                match = _RPRT.fullmatch(line)
                if match:
                    self._raise_for_code(int(match.group(1)), command)
                    return _parse_pairs(lines)
                lines.append(line)

    async def request_lines(self, command: str, count: int) -> list[str]:
        """Send ``<command>`` in the plain protocol and return up to ``count`` reply lines.

        Plain replies carry no ``RPRT`` after a value, so the reply is ``count`` bare lines,
        unless its first line is ``RPRT <code>``: that line alone is the whole reply.

        Args:
            command: Command and arguments, such as ``F 145800000``.
            count: Number of lines a value reply has.

        Returns:
            The reply lines, or an empty list for ``RPRT 0``.

        Raises:
            ConnectionError: If not connected, or the peer closes before the reply ends.
            TimeoutError: If the whole exchange takes longer than the timeout.
            NotImplementedError: If the daemon reports the command unsupported.
            OSError: If the daemon reports a link error.
            CommandRejected: For any other non-zero ``RPRT`` code, positive ones included.
        """
        if self._reader is None or self._writer is None:
            raise ConnectionError(f"{self._name}: not connected")
        async with asyncio.timeout(self._timeout_s):
            self._writer.write(f"{command}\n".encode())
            await self._writer.drain()
            lines = [await self._read_line(self._reader)]
            match = _RPRT.fullmatch(lines[0])
            if match:
                self._raise_for_code(int(match.group(1)), command)
                return []
            while len(lines) < count:
                lines.append(await self._read_line(self._reader))
            return lines

    async def _read_line(self, reader: asyncio.StreamReader) -> str:
        raw = await reader.readline()
        if not raw:
            raise ConnectionError(f"{self._name}: connection closed before the reply ended")
        return raw.decode(errors="replace").strip()

    def _raise_for_code(self, code: int, command: str) -> None:
        if code == 0:
            return
        if code in _UNSUPPORTED:
            raise NotImplementedError(f"{self._name}: {command} unsupported (RPRT {code})")
        if code in _LINK_ERRORS:
            raise OSError(f"{self._name}: daemon reported link error {code}")
        raise CommandRejected(f"{self._name}: {command} refused (RPRT {code})")


def _parse_pairs(lines: list[str]) -> dict[str, str]:
    pairs: dict[str, str] = {}
    for line in lines:
        key, separator, value = line.partition(":")
        if separator:
            pairs[key.strip()] = value.strip()
    return pairs
