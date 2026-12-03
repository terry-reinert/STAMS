"""SatNOGS DB sources: transmitter records (uplink/downlink/mode) and element sets.

SatNOGS DB is a community database run by the Libre Space Foundation. Its data is
licensed CC BY-SA 4.0.
"""

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from stams.catalog.models import ElementSet, ParseReport, Transponder
from stams.catalog.omm import parse_tle_text
from stams.sources.base import PoliteFetcher

SATNOGS_INTERVAL = timedelta(hours=24)
SOURCE_NAME = "satnogs"
_SUBTONE = re.compile(r"(?<!\d)(\d{2,3}\.\d) ?Hz")
_CTCSS_RANGE_HZ = (60.0, 260.0)
_KINDS: dict[str, Literal["transmitter", "transceiver", "transponder"]] = {
    "transmitter": "transmitter",
    "transceiver": "transceiver",
    "transponder": "transponder",
}
_TLE_LINES = ("tle0", "tle1", "tle2")


class SatnogsSettings(BaseModel):
    """Settings shared by the SatNOGS sources.

    Attributes:
        base_url: SatNOGS DB API root.
        service: Transmitter service filter.
    """

    base_url: str = "https://db.satnogs.org/api"
    service: str = "Amateur"


def _require_settings(settings: BaseModel) -> SatnogsSettings:
    if not isinstance(settings, SatnogsSettings):
        msg = f"expected SatnogsSettings, got {type(settings).__name__}"
        raise TypeError(msg)
    return settings


def _json_list(text: str, url: str, fetcher: PoliteFetcher, key: str) -> list[dict[str, Any]]:
    """Parse a JSON list body, discarding the cached copy when it is not one."""
    try:
        body = json.loads(text)
        if not isinstance(body, list):
            msg = f"expected a JSON list from {url}, got {type(body).__name__}"
            raise ValueError(msg)
    except ValueError:
        fetcher.discard(key)
        raise
    return body


def _subtone_hz(description: str) -> float | None:
    match = _SUBTONE.search(description)
    if match is None:
        return None
    value = float(match.group(1))
    low, high = _CTCSS_RANGE_HZ
    return value if low <= value <= high else None


def transmitter_to_transponder(record: dict[str, Any], fetched_at: datetime) -> Transponder:
    """Map one SatNOGS transmitter record to a ``Transponder``.

    Args:
        record: A transmitter object from the SatNOGS DB API.
        fetched_at: Retrieval time. Transponder records carry no timestamp, so unused.

    Returns:
        The mapped transponder, with ``source`` set to ``"satnogs"``.

    Raises:
        ValueError: If ``uuid`` or ``norad_cat_id`` is missing, or a field fails validation.
    """
    del fetched_at
    for field in ("uuid", "norad_cat_id"):
        if record.get(field) is None:
            msg = f"missing {field}"
            raise ValueError(msg)
    kind = str(record.get("type", "")).lower()
    description = record.get("description") or ""
    subtone = _subtone_hz(description)
    return Transponder(
        uuid=record["uuid"],
        norad_id=record["norad_cat_id"],
        description=description,
        kind=_KINDS.get(kind, "transmitter"),
        uplink_low_hz=record.get("uplink_low"),
        uplink_high_hz=record.get("uplink_high"),
        downlink_low_hz=record.get("downlink_low"),
        downlink_high_hz=record.get("downlink_high"),
        uplink_mode=record.get("uplink_mode"),
        downlink_mode=record.get("mode"),
        inverting=bool(record.get("invert", False)),
        baud=record.get("baud"),
        subtone_hz=subtone,
        callsign=None,
        status=record.get("status") or "active",
        source=SOURCE_NAME,
    )


def _describe(error: ValueError) -> str:
    if isinstance(error, ValidationError):
        return "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors())
    return str(error)


def _parse_one_tle(raw: dict[str, Any], fetched_at: datetime) -> tuple[list[ElementSet], list[str]]:
    """Parse one record's three lines on their own, never joining them with other records."""
    lines = [raw[line] for line in _TLE_LINES]
    if any(not isinstance(line, str) or "\n" in line or "\r" in line for line in lines):
        return [], ["a line is not a single line of text"]
    if lines[0].startswith(("1 ", "2 ")):
        return [], ["name line looks like an element line"]
    records, report = parse_tle_text("\n".join(lines), SOURCE_NAME, fetched_at)
    if len(records) != 1 or report.skipped:
        return [], report.skipped or ["did not parse as one element set"]
    return records, []


class SatnogsTransmitterSource:
    """Transponder source reading the SatNOGS DB transmitters endpoint.

    Attributes:
        name: Plugin name.
        settings_model: Settings validation model.
        interval: Minimum time between downloads.
    """

    name = "satnogs_transmitters"
    settings_model = SatnogsSettings
    interval = SATNOGS_INTERVAL

    def __init__(
        self,
        settings: BaseModel,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Create the source.

        Args:
            settings: A ``SatnogsSettings`` instance.
            now: Clock returning the current UTC time.

        Raises:
            TypeError: If ``settings`` is not ``SatnogsSettings``.
        """
        self._settings = _require_settings(settings)
        self._now = now

    async def fetch(self, fetcher: PoliteFetcher) -> tuple[list[Transponder], ParseReport]:
        """Download and map every transmitter, dropping records marked invalid.

        Args:
            fetcher: Polite fetcher providing the cache and halt-on-error behaviour.

        Returns:
            The transponders and a report naming each malformed record by uuid.

        Raises:
            SourceHalted: On a non-200 response.
            SourceUnavailable: On a transport failure, including timeouts.
            ValueError: If the response body is not a JSON list.
        """
        settings = self._settings
        url = f"{settings.base_url}/transmitters/?format=json&service={settings.service}"
        text = await fetcher.get_text(url, min_age=self.interval, key="satnogs-transmitters")
        fetched_at = self._now()
        records: list[Transponder] = []
        skipped: list[str] = []
        for raw in _json_list(text, url, fetcher, "satnogs-transmitters"):
            if not isinstance(raw, dict):
                skipped.append(f"transmitter record is not an object: {raw!r:.60}")
                continue
            if raw.get("status") == "invalid":
                continue
            try:
                records.append(transmitter_to_transponder(raw, fetched_at))
            except ValueError as error:
                skipped.append(f"transmitter {raw.get('uuid', '?')}: {_describe(error)}")
        return records, ParseReport(records=len(records), skipped=skipped)


class SatnogsTleSource:
    """Element source reading the SatNOGS DB TLE endpoint.

    Attributes:
        name: Plugin name.
        settings_model: Settings validation model.
        interval: Minimum time between downloads.
    """

    name = "satnogs_tle"
    settings_model = SatnogsSettings
    interval = SATNOGS_INTERVAL

    def __init__(
        self,
        settings: BaseModel,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Create the source.

        Args:
            settings: A ``SatnogsSettings`` instance.
            now: Clock returning the current UTC time, stamped on each record.

        Raises:
            TypeError: If ``settings`` is not ``SatnogsSettings``.
        """
        self._settings = _require_settings(settings)
        self._now = now

    async def fetch(self, fetcher: PoliteFetcher) -> tuple[list[ElementSet], ParseReport]:
        """Download the TLE list and parse it as three-line element text.

        Args:
            fetcher: Polite fetcher providing the cache and halt-on-error behaviour.

        Returns:
            Parsed element sets and a report that also lists records missing a line.

        Raises:
            SourceHalted: On a non-200 response.
            SourceUnavailable: On a transport failure, including timeouts.
            ValueError: If the response body is not a JSON list.
        """
        url = f"{self._settings.base_url}/tle/?format=json"
        text = await fetcher.get_text(url, min_age=self.interval, key="satnogs-tle")
        fetched_at = self._now()
        records: list[ElementSet] = []
        skipped: list[str] = []
        for raw in _json_list(text, url, fetcher, "satnogs-tle"):
            if not isinstance(raw, dict):
                skipped.append(f"tle record is not an object: {raw!r:.60}")
                continue
            label = raw.get("norad_cat_id", "?")
            missing = [line for line in _TLE_LINES if not raw.get(line)]
            if missing:
                skipped.append(f"tle {label}: missing {', '.join(missing)}")
                continue
            parsed, problems = _parse_one_tle(raw, fetched_at)
            records.extend(parsed)
            skipped.extend(f"tle {label}: {problem}" for problem in problems)
        return records, ParseReport(records=len(records), skipped=skipped)
