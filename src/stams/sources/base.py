"""Source protocols and the polite HTTP fetcher every source goes through."""

import os
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol, runtime_checkable

import httpx
from pydantic import BaseModel

from stams.catalog.models import ElementSet, ParseReport, Transponder


class SourceHalted(Exception):  # noqa: N818 - name fixed by the plugin interface
    """A server refused a request, so the source must not be retried automatically.

    Attributes:
        status_code: HTTP status code, or None when no status applies.
        message: Human-readable description, also the string form.
    """

    def __init__(self, status_code: int | None, message: str) -> None:
        """Store the status code and message."""
        super().__init__(message)
        self.status_code = status_code
        self.message = message


class SourceUnavailable(Exception):  # noqa: N818 - names the condition, like SourceHalted
    """A request never reached the server (DNS, connect, or timeout failure).

    The source is retried at its next interval; it does not halt.
    """


class PoliteFetcher:
    """HTTP GET with a disk cache that stops at the first sign of trouble.

    A cache file younger than the requested minimum age is returned without
    any request. A cache file dated in the future counts as stale. Any non-200
    response raises ``SourceHalted`` and a transport failure raises
    ``SourceUnavailable``; both leave the cache untouched.
    """

    def __init__(
        self,
        cache_dir: Path,
        client: httpx.AsyncClient,
        user_agent: str,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Create a fetcher.

        Args:
            cache_dir: Directory holding one ``<key>.txt`` file per cached body.
            client: HTTP client used for requests.
            user_agent: Value of the ``User-Agent`` header.
            now: Clock returning the current UTC time.
        """
        self._cache_dir = cache_dir
        self._client = client
        self._user_agent = user_agent
        self._now = now

    def _path(self, key: str) -> Path:
        return self._cache_dir / f"{key}.txt"

    def cache_mtime(self, key: str) -> datetime | None:
        """Return when the cache file for ``key`` was last written, or None if absent."""
        try:
            mtime = self._path(key).stat().st_mtime
        except FileNotFoundError:
            return None
        return datetime.fromtimestamp(mtime, UTC)

    def cache_age(self, key: str) -> timedelta | None:
        """Return the age of the cache file for ``key``, or None if absent."""
        mtime = self.cache_mtime(key)
        return None if mtime is None else self._now() - mtime

    async def get_text(self, url: str, *, min_age: timedelta, key: str) -> str:
        """Return the body at ``url``, from cache when younger than ``min_age``.

        Args:
            url: Address to fetch.
            min_age: Cache files younger than this are returned without a request.
            key: Cache file stem.

        Returns:
            The response body text.

        Raises:
            SourceHalted: On a non-200 status.
            SourceUnavailable: On a transport error, including timeouts, or when the
                response body is empty or whitespace-only (nothing is cached).
        """
        cached = self._read_fresh(key, min_age)
        if cached is not None:
            return cached
        try:
            response = await self._client.get(
                url, headers={"User-Agent": self._user_agent, "Accept-Encoding": "gzip"}
            )
        except httpx.TransportError as exc:
            raise SourceUnavailable(f"{url}: {exc}") from exc
        if response.status_code != httpx.codes.OK:
            code = response.status_code
            raise SourceHalted(code, f"{url} returned HTTP {code}")
        if not response.text.strip():
            raise SourceUnavailable(f"{url}: empty body")
        self._write_cache(key, response.text)
        return response.text

    def discard(self, key: str) -> None:
        """Delete the cache file for ``key``, if any.

        Sources call this when a cached body turns out to be unparseable, so the
        next attempt requests it again instead of reusing the bad copy.
        """
        self._path(key).unlink(missing_ok=True)

    def reuse_cache(self, key: str, *, verified_at: datetime) -> str | None:
        """Return the cached body for ``key`` regardless of age and re-date it.

        Used when a cheaper check shows the upstream data has not changed. The file
        is stamped ``verified_at``, the time of that check, so it never looks newer
        than the evidence for it. Returns None when there is no cache file.

        Args:
            key: Cache file stem.
            verified_at: When the body was last confirmed current.
        """
        try:
            body = self._path(key).read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        stamp = verified_at.timestamp()
        os.utime(self._path(key), (stamp, stamp))
        return body

    def _read_fresh(self, key: str, min_age: timedelta) -> str | None:
        age = self.cache_age(key)
        if age is None or age < timedelta(0) or age >= min_age:
            return None
        try:
            return self._path(key).read_text(encoding="utf-8")
        except FileNotFoundError:
            return None

    def _write_cache(self, key: str, body: str) -> None:
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=self._cache_dir, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(body)
            stamp = self._now().timestamp()
            os.utime(tmp_name, (stamp, stamp))
            os.replace(tmp_name, self._path(key))
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise


@runtime_checkable
class ElementSource(Protocol):
    """A feed of orbital element sets.

    Attributes:
        name: Plugin name.
        settings_model: Pydantic model validating the source's settings.
        interval: Minimum time between fetches.
    """

    name: str
    settings_model: type[BaseModel]
    interval: timedelta

    def __init__(self, settings: BaseModel) -> None:
        """Create the source from validated settings."""
        ...

    async def fetch(self, fetcher: PoliteFetcher) -> tuple[list[ElementSet], ParseReport]:
        """Fetch and parse the current element sets."""
        ...


@runtime_checkable
class TransponderSource(Protocol):
    """A feed of transponder records.

    Attributes:
        name: Plugin name.
        settings_model: Pydantic model validating the source's settings.
        interval: Minimum time between fetches.
    """

    name: str
    settings_model: type[BaseModel]
    interval: timedelta

    def __init__(self, settings: BaseModel) -> None:
        """Create the source from validated settings."""
        ...

    async def fetch(self, fetcher: PoliteFetcher) -> tuple[list[Transponder], ParseReport]:
        """Fetch and parse the current transponder records."""
        ...
