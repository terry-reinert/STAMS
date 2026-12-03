"""Tests for the session-wide network guard defined in conftest."""

import socket

import pytest

DISABLED = "network access is disabled in tests"
BLOCKED = [("93.184.216.34", 80), ("example.test", 80), ("2001:db8::1", 80)]


@pytest.mark.parametrize("address", BLOCKED)
def test_network_guard_blocks_sockets(address: tuple[str, int]) -> None:
    """Connecting to a non-loopback address raises before any packet is sent."""
    with socket.socket() as sock, pytest.raises(RuntimeError, match=DISABLED):
        sock.connect(address)


@pytest.mark.parametrize("address", BLOCKED)
def test_network_guard_blocks_connect_ex(address: tuple[str, int]) -> None:
    """The non-raising connect variant is guarded too."""
    with socket.socket() as sock, pytest.raises(RuntimeError, match=DISABLED):
        sock.connect_ex(address)


def test_network_guard_blocks_loopback_lookalike_hostnames() -> None:
    """Only the literal name localhost counts as loopback."""
    with socket.socket() as sock, pytest.raises(RuntimeError, match=DISABLED):
        sock.connect(("localhost.example.test", 80))


def test_network_guard_allows_loopback() -> None:
    """Loopback connections reach the OS, which refuses the unused port."""
    with socket.socket() as sock:
        assert sock.connect_ex(("127.0.0.1", 9)) != 0


def test_network_guard_allows_unix_sockets() -> None:
    """Unix socket paths are not network access."""
    with socket.socket(socket.AF_UNIX) as sock:
        assert sock.connect_ex("/nonexistent-stams.sock") != 0
