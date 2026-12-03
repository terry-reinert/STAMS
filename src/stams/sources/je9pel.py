"""JE9PEL amateur satellite frequency list: a semicolon-delimited CSV with callsigns and modes.

Columns, without a header row: name, NORAD number, uplink, downlink, beacon, mode,
callsign, status. Frequencies are in MHz.
"""

import hashlib
import logging
import math
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel

from stams.catalog.models import ParseReport, Transponder
from stams.sources.base import PoliteFetcher

_LOG = logging.getLogger("stams.sources")
JE9PEL_INTERVAL = timedelta(days=7)
SOURCE_NAME = "je9pel"
_COLUMNS = 8
_HZ_PER_MHZ = 1_000_000


class Je9pelSettings(BaseModel):
    """Settings for the JE9PEL source.

    Attributes:
        url: Frequency list CSV URL.
    """

    url: str = "https://www.ne.jp/asahi/hamradio/je9pel/satslist.csv"


def _parse_mhz(text: str) -> tuple[int, int, bool] | None:
    """Return ``(low_hz, high_hz, descending)`` for a frequency column, or None if empty."""
    first = text.split("/", maxsplit=1)[0].strip()
    if not first:
        return None
    mhz = [float(part) for part in first.split("-")]
    if not all(math.isfinite(value) for value in mhz):
        msg = f"non-finite frequency {first!r}"
        raise ValueError(msg)
    parts = [round(value * _HZ_PER_MHZ) for value in mhz]
    low, high = min(parts), max(parts)
    return low, high, parts[0] > parts[-1]


def _mode_slug(mode: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", mode.lower()).strip("-") or "none"


def _row_id(
    norad: str,
    up: tuple[int, int, bool] | None,
    down: tuple[int, int, bool] | None,
    mode: str,
) -> str:
    edges = [str(edge) for band in (up, down) for edge in (band[:2] if band else (0, 0))]
    digest = hashlib.sha256(mode.encode()).hexdigest()[:8]
    return ":".join((SOURCE_NAME, norad, *edges, _mode_slug(mode), digest))


def parse_je9pel_row(fields: list[str], fetched_at: datetime) -> Transponder | None:
    """Map one JE9PEL CSV row to a ``Transponder``.

    The UUID is ``je9pel:{norad}:{uplink_low_hz}:{uplink_high_hz}:{downlink_low_hz}:
    {downlink_high_hz}:{mode}:{hash}`` (one string, no space), with 0 for a missing
    frequency and ``none`` for a missing mode. The downlink falls back to the beacon.
    The mode is lowercased with each run of other characters replaced by ``-``. The
    hash is the first 8 hex characters of the SHA-256 of the mode text as written in
    the row, trimmed of surrounding whitespace, so rows that share every frequency edge
    and the slugged mode but differ in free text still get distinct ids. The UUID
    survives lines being added, removed, or reordered, and edits to the name, callsign,
    or status. Operator overrides keyed by it keep their target across weekly downloads.

    Args:
        fields: Row columns. Rows shorter than eight columns are padded with empty strings.
        fetched_at: Retrieval time. Transponder records carry no timestamp, so unused.

    Returns:
        The transponder, or None when the NORAD number is missing or not an integer,
        or when the row has no uplink, downlink, or beacon frequency.

    Raises:
        ValueError: If a frequency column holds text that is not a number.
    """
    del fetched_at
    name, norad, uplink, downlink, beacon, mode, callsign, status = [
        *(field.strip() for field in fields),
        *[""] * _COLUMNS,
    ][:_COLUMNS]
    if not norad.isdecimal():
        return None
    up = _parse_mhz(uplink)
    down = _parse_mhz(downlink or beacon)
    if up is None and down is None:
        return None
    description = f"{name} {mode}".strip()
    return Transponder(
        uuid=_row_id(norad, up, down, mode),
        norad_id=int(norad),
        description=description,
        kind="transponder" if up and down else "transmitter",
        uplink_low_hz=up[0] if up else None,
        uplink_high_hz=up[1] if up else None,
        downlink_low_hz=down[0] if down else None,
        downlink_high_hz=down[1] if down else None,
        uplink_mode=mode or None,
        downlink_mode=mode or None,
        inverting=bool(down and down[2]),
        baud=None,
        subtone_hz=None,
        callsign=callsign or None,
        status="active" if not status or status.lower().startswith("active") else "inactive",
        source=SOURCE_NAME,
    )


class Je9pelSource:
    """Transponder source reading the JE9PEL frequency list.

    Attributes:
        name: Plugin name.
        settings_model: Settings validation model.
        interval: Minimum time between downloads.
    """

    name = SOURCE_NAME
    settings_model = Je9pelSettings
    interval = JE9PEL_INTERVAL

    def __init__(
        self,
        settings: BaseModel,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Create the source.

        Args:
            settings: A ``Je9pelSettings`` instance.
            now: Clock returning the current UTC time.

        Raises:
            TypeError: If ``settings`` is not ``Je9pelSettings``.
        """
        if not isinstance(settings, Je9pelSettings):
            msg = f"expected Je9pelSettings, got {type(settings).__name__}"
            raise TypeError(msg)
        self._settings = settings
        self._now = now

    async def fetch(self, fetcher: PoliteFetcher) -> tuple[list[Transponder], ParseReport]:
        """Download the CSV and map each usable row.

        Args:
            fetcher: Polite fetcher providing the cache and halt-on-error behaviour.

        Returns:
            The transponders and a report naming each row with an unreadable frequency.

        Raises:
            SourceHalted: On a non-200 response.
            SourceUnavailable: On a transport failure, including timeouts.
        """
        text = await fetcher.get_text(self._settings.url, min_age=self.interval, key="je9pel")
        fetched_at = self._now()
        records: list[Transponder] = []
        skipped: list[str] = []
        for index, line in enumerate(text.splitlines()):
            if not line.strip():
                continue
            try:
                record = parse_je9pel_row(line.split(";"), fetched_at)
            except ValueError as error:
                skipped.append(f"line {index}: {error}")
                continue
            if record is not None:
                records.append(record)
        if skipped:
            _LOG.warning("je9pel: skipped %d unparseable row(s)", len(skipped))
        return records, ParseReport(records=len(records), skipped=skipped)
