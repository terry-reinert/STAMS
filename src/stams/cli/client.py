"""Synchronous HTTP client for the STAMS API."""

import json
from types import TracebackType
from typing import Any, Self

import httpx

API_PREFIX = "/api/v1"
TIMEOUT_S = 10.0


class ApiError(Exception):
    """The server answered with an error, or could not be reached.

    Attributes:
        status: HTTP status code, or 0 when the server could not be reached.
        detail: Operator-facing explanation.
    """

    def __init__(self, status: int, detail: str) -> None:
        """Create the error.

        Args:
            status: HTTP status code, or 0 for a connection failure.
            detail: Operator-facing explanation.
        """
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _describe(response: httpx.Response) -> str:
    try:
        detail = response.json()["detail"]
    except ValueError, KeyError, TypeError:
        return response.text.strip() or response.reason_phrase
    if isinstance(detail, str):
        return detail
    if isinstance(detail, dict) and {"field", "message"} <= detail.keys():
        return f"{detail['field']}: {detail['message']}"
    if isinstance(detail, list) and all(isinstance(i, dict) and "msg" in i for i in detail):
        return "\n".join(
            ".".join(str(part) for part in item.get("loc", [])) + f": {item['msg']}"
            for item in detail
        )
    return json.dumps(detail)


class ApiClient:
    """Calls the STAMS HTTP API and returns parsed JSON.

    Every non-2xx answer raises ``ApiError`` with the response's ``detail``.
    """

    def __init__(self, url: str) -> None:
        """Create a client for a server.

        Args:
            url: Server base URL, for example ``http://127.0.0.1:8730``.
        """
        self._url = url
        self._http = httpx.Client(base_url=url, timeout=TIMEOUT_S)

    def __enter__(self) -> Self:
        """Return the client for use in a ``with`` block."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Close the connection pool."""
        self._http.close()

    def _send(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = self._http.request(method, f"{API_PREFIX}{path}", **kwargs)
        except httpx.HTTPError as err:
            raise ApiError(0, f"cannot reach {self._url}: {err}") from err
        if not response.is_success:
            raise ApiError(response.status_code, _describe(response))
        if response.status_code == httpx.codes.NO_CONTENT:
            return None
        try:
            return response.json()
        except ValueError as err:
            raise ApiError(response.status_code, "response was not JSON") from err

    def get(self, path: str, **params: Any) -> Any:
        """GET ``path`` with query parameters."""
        return self._send("GET", path, params=params)

    def post(self, path: str, json: Any = None) -> Any:
        """POST an optional JSON body."""
        return self._send("POST", path, json=json)

    def patch(self, path: str, json: Any) -> Any:
        """PATCH a JSON body."""
        return self._send("PATCH", path, json=json)
