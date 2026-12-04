"""Refuse cross-origin requests that change state, until the API has token auth."""

import json
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

READ_ONLY_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443}
REFUSAL = "request origin does not match the station host"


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
    """ASGI middleware refusing cross-origin state-changing requests and handshakes.

    GET, HEAD, and OPTIONS requests pass, since they change nothing. Every other HTTP
    method and every WebSocket handshake is refused when its ``Origin`` differs from
    the ``Host``, or when it has no ``Origin`` and ``Sec-Fetch-Site`` is ``cross-site``.
    Clients that send neither header, such as the command line client, pass.
    """

    def __init__(self, app: ASGIApp) -> None:
        """Wrap ``app``."""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Refuse a cross-origin guarded request, else pass it to the wrapped app."""
        if scope["type"] == "websocket" and _is_cross_origin(Headers(scope=scope)):
            await send({"type": "websocket.close", "code": 1008, "reason": REFUSAL})
            return
        guarded = scope["type"] == "http" and scope["method"] not in READ_ONLY_METHODS
        if guarded and _is_cross_origin(Headers(scope=scope)):
            await _send_refusal(send)
            return
        await self.app(scope, receive, send)


async def _send_refusal(send: Send) -> None:
    body = json.dumps({"detail": REFUSAL}, separators=(",", ":")).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    await send({"type": "http.response.start", "status": 403, "headers": headers})
    await send({"type": "http.response.body", "body": body})
