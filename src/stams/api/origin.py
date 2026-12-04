"""Refuse requests from other origins and for unexpected hosts, until the API has token auth."""

import json
from collections.abc import Callable
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

READ_ONLY_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443}
WILDCARD_HOSTS = frozenset({"0.0.0.0", "::"})
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
REFUSAL = "request origin does not match the station host"
AllowedHosts = Callable[[], frozenset[str] | None]


def host_name(host: str) -> str | None:
    """Return the lowercase hostname of a ``Host`` header value, without port or trailing dot."""
    try:
        name = urlsplit(f"//{host}").hostname
    except ValueError:
        return None
    return name.rstrip(".") if name else None


def allowed_host_names(bind_host: str, extra: list[str]) -> frozenset[str] | None:
    """Return the hostnames a request may name, or None to accept any.

    Loopback names, a specific bind host, and ``extra`` are allowed. A wildcard bind
    with no ``extra`` accepts any host.
    """
    if bind_host in WILDCARD_HOSTS and not extra:
        return None
    names = set(LOOPBACK_HOSTS)
    if bind_host not in WILDCARD_HOSTS:
        names.add(bind_host.strip("[]").lower())
    names.update(name.strip("[]").lower().rstrip(".") for name in extra)
    return frozenset(names)


def origins_match(origin: str, host: str) -> bool:
    """Return True when an ``Origin`` header names the same host and port as ``Host``.

    The scheme is ignored beyond supplying the default port, hosts compare without
    regard to case, and a missing port is the scheme's default.
    """
    try:
        parsed = urlsplit(origin)
        wanted = urlsplit(f"//{host}")
        default = DEFAULT_PORTS.get(parsed.scheme)
        origin_port = parsed.port or default
        host_port = wanted.port or default
    except ValueError:
        return False
    if not parsed.hostname or not wanted.hostname or default is None:
        return False
    return parsed.hostname == wanted.hostname and origin_port == host_port


def _is_cross_origin(headers: Headers) -> bool:
    origin = headers.get("origin")
    if origin is not None:
        return not origins_match(origin, headers.get("host", ""))
    return headers.get("sec-fetch-site") == "cross-site"


class OriginGuard:
    """ASGI middleware refusing requests from other origins and for unexpected hosts.

    Every request and WebSocket handshake is refused when its ``Host`` names a host
    outside the allowed set, which stops a page that rebinds its own name to the
    station from reading or driving it. GET, HEAD, and OPTIONS requests are otherwise
    allowed, since they change nothing. Every other HTTP method and every WebSocket
    handshake is also refused when its ``Origin`` differs from the ``Host``, or when it
    has no ``Origin`` and ``Sec-Fetch-Site`` is ``cross-site``. Clients that send
    neither header, such as the command line client, pass.
    """

    def __init__(self, app: ASGIApp, allowed_hosts: AllowedHosts) -> None:
        """Wrap ``app``; ``allowed_hosts`` returns the permitted hostnames, None for any."""
        self.app = app
        self.allowed_hosts = allowed_hosts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Refuse a disallowed request, else pass it to the wrapped app."""
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        reason = self._refusal(scope, headers)
        if reason is None:
            await self.app(scope, receive, send)
        elif scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008, "reason": reason})
        else:
            await _send_refusal(send, reason)

    def _refusal(self, scope: Scope, headers: Headers) -> str | None:
        allowed = self.allowed_hosts()
        host = headers.get("host", "")
        if allowed is not None and host_name(host) not in allowed:
            return f"host {host!r} is not an allowed station host; set server.allowed_hosts"
        state_changing = scope["type"] == "websocket" or scope["method"] not in READ_ONLY_METHODS
        if state_changing and _is_cross_origin(headers):
            return REFUSAL
        return None


async def _send_refusal(send: Send, reason: str) -> None:
    body = json.dumps({"detail": reason}, separators=(",", ":")).encode()
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
    ]
    await send({"type": "http.response.start", "status": 403, "headers": headers})
    await send({"type": "http.response.body", "body": body})
