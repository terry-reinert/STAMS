"""Celestrak orbital element source (OMM CSV, one download per group per two hours)."""

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated
from urllib.parse import quote, urljoin

from pydantic import BaseModel, StringConstraints

from stams.catalog.models import ElementSet, ParseReport
from stams.catalog.omm import parse_omm_csv
from stams.sources.base import PoliteFetcher, SourceUnavailable

_LOG = logging.getLogger("stams.sources")
CELESTRAK_INTERVAL = timedelta(hours=2)
INDEX_PATH = "/SpaceData/jsonDir.php"
INDEX_KEY = "celestrak-index"
GroupName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]+$")]


class CelestrakSettings(BaseModel):
    """Settings for the Celestrak source.

    Attributes:
        groups: Celestrak group names to download, in order. Each may contain only
            letters, digits, ``-`` and ``_``.
        base_url: General-perturbations query endpoint.
    """

    groups: list[GroupName] = ["amateur", "cubesat", "satnogs", "stations"]
    base_url: str = "https://celestrak.org/NORAD/elements/gp.php"


class CelestrakSource:
    """Element source downloading OMM CSV groups from Celestrak.

    The first halted group halts the whole source: later groups are not requested.

    Attributes:
        name: Plugin name.
        settings_model: Settings validation model.
        interval: Minimum time between downloads of a group.
    """

    name = "celestrak"
    settings_model = CelestrakSettings
    interval = CELESTRAK_INTERVAL

    def __init__(
        self,
        settings: BaseModel,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Create the source.

        Args:
            settings: A ``CelestrakSettings`` instance.
            now: Clock returning the current UTC time, stamped on each record.

        Raises:
            TypeError: If ``settings`` is not ``CelestrakSettings``.
        """
        if not isinstance(settings, CelestrakSettings):
            msg = f"expected CelestrakSettings, got {type(settings).__name__}"
            raise TypeError(msg)
        self._settings = settings
        self._now = now

    async def fetch(self, fetcher: PoliteFetcher) -> tuple[list[ElementSet], ParseReport]:
        """Download and parse every configured group.

        Args:
            fetcher: Polite fetcher providing the cache and halt-on-error behaviour.

        Returns:
            All parsed element sets and a merged report whose skip lines are
            prefixed with the group name.

        Raises:
            SourceHalted: On the first non-200 response.
            SourceUnavailable: On a transport failure, including timeouts.
        """
        records: list[ElementSet] = []
        skipped: list[str] = []
        index = _LazyIndex(self, fetcher)
        for group in self._settings.groups:
            key = f"celestrak-{group}"
            text = await self._unchanged_cache(fetcher, index, group, key)
            if text is None:
                url = f"{self._settings.base_url}?GROUP={quote(group, safe='')}&FORMAT=CSV"
                text = await fetcher.get_text(url, min_age=self.interval, key=key)
            parsed, report = parse_omm_csv(text, source=self.name, fetched_at=self._now())
            records.extend(parsed)
            skipped.extend(f"{group}: {line}" for line in report.skipped)
        return records, ParseReport(records=len(records), skipped=skipped)

    async def _unchanged_cache(
        self, fetcher: PoliteFetcher, index: _LazyIndex, group: str, key: str
    ) -> str | None:
        """Return the stale cached group when the index shows no newer data, else None."""
        age = fetcher.cache_age(key)
        if age is None or timedelta(0) <= age < self.interval:
            return None
        modified = await index.modified(group)
        if modified is None or modified > self._now() - age:
            return None
        return fetcher.reuse_cache(key)

    @property
    def index_url(self) -> str:
        """Address of the Celestrak file index, on the same host as ``base_url``."""
        return urljoin(self._settings.base_url, INDEX_PATH)


class _LazyIndex:
    """The Celestrak file index, fetched at most once and only when first needed."""

    def __init__(self, source: CelestrakSource, fetcher: PoliteFetcher) -> None:
        self._source = source
        self._fetcher = fetcher
        self._loaded = False
        self._entries: dict[str, datetime] = {}

    async def modified(self, group: str) -> datetime | None:
        """Return when the group's file last changed, or None when unknown."""
        if not self._loaded:
            self._loaded = True
            self._entries = await self._load()
        return self._entries.get(group)

    async def _load(self) -> dict[str, datetime]:
        url = self._source.index_url
        try:
            text = await self._fetcher.get_text(url, min_age=self._source.interval, key=INDEX_KEY)
            return _parse_index(text)
        except (SourceUnavailable, ValueError, TypeError, KeyError) as exc:
            self._fetcher.discard(INDEX_KEY)
            _LOG.warning("celestrak index %s unusable (%s); downloading groups normally", url, exc)
            return {}


def _parse_index(text: str) -> dict[str, datetime]:
    """Map group name to last-modified time from the index body.

    The index is a JSON list of objects with ``name`` (``<group>.csv``) and an
    ISO 8601 ``lastmod``. Entries without a timezone are taken as UTC.

    Raises:
        ValueError: If the body is not that shape.
    """
    body = json.loads(text)
    if not isinstance(body, list):
        msg = f"expected a JSON list, got {type(body).__name__}"
        raise ValueError(msg)
    entries: dict[str, datetime] = {}
    for item in body:
        name = item["name"]
        modified = datetime.fromisoformat(item["lastmod"])
        if modified.tzinfo is None:
            modified = modified.replace(tzinfo=UTC)
        entries[name.removesuffix(".csv")] = modified
    return entries
