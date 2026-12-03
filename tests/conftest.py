"""Session-wide test configuration."""

import ipaddress
import socket
from collections.abc import Callable, Iterator
from typing import Any

import pytest


def _is_local(address: Any) -> bool:
    """Return True for Unix socket paths and loopback hosts."""
    if not isinstance(address, tuple):
        return True
    host = address[0]
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _guarded(real: Callable[..., Any]) -> Callable[..., Any]:
    def wrapper(self: socket.socket, address: Any, *args: Any) -> Any:
        if not _is_local(address):
            raise RuntimeError(f"network access is disabled in tests: {address!r}")
        return real(self, address, *args)

    return wrapper


@pytest.fixture(autouse=True, scope="session")
def _block_network() -> Iterator[None]:
    """Refuse socket connections to anything but loopback and Unix sockets."""
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex
    socket.socket.connect = _guarded(real_connect)  # ty: ignore[invalid-assignment]
    socket.socket.connect_ex = _guarded(real_connect_ex)  # ty: ignore[invalid-assignment]
    try:
        yield
    finally:
        socket.socket.connect = real_connect
        socket.socket.connect_ex = real_connect_ex
