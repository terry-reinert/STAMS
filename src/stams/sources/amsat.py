"""AMSAT orbital element source: the daily bare-TLE bulletin and an optional OMM JSON feed."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel

from stams.catalog.models import ElementSet, ParseReport
from stams.catalog.omm import parse_omm_json, parse_tle_text
from stams.sources.base import PoliteFetcher

AMSAT_INTERVAL = timedelta(hours=24)


class AmsatSettings(BaseModel):
    """Settings for the AMSAT source.

    Attributes:
        tle_url: Bare-TLE bulletin URL.
        omm_url: Beta OMM JSON feed URL. The feed is skipped when unset.
    """

    tle_url: str = "https://www.amsat.org/tle/current/nasabare.txt"
    omm_url: str | None = None


class AmsatSource:
    """Element source reading AMSAT's TLE bulletin and, optionally, its OMM JSON feed.

    Attributes:
        name: Plugin name.
        settings_model: Settings validation model.
        interval: Minimum time between downloads.
    """

    name = "amsat"
    settings_model = AmsatSettings
    interval = AMSAT_INTERVAL

    def __init__(
        self,
        settings: BaseModel,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Create the source.

        Args:
            settings: An ``AmsatSettings`` instance.
            now: Clock returning the current UTC time, stamped on each record.

        Raises:
            TypeError: If ``settings`` is not ``AmsatSettings``.
        """
        if not isinstance(settings, AmsatSettings):
            msg = f"expected AmsatSettings, got {type(settings).__name__}"
            raise TypeError(msg)
        self._settings = settings
        self._now = now

    async def fetch(self, fetcher: PoliteFetcher) -> tuple[list[ElementSet], ParseReport]:
        """Download the TLE bulletin and, when configured, the OMM JSON feed.

        Args:
            fetcher: Polite fetcher providing the cache and halt-on-error behaviour.

        Returns:
            Records from both feeds and a merged report whose skip lines are
            prefixed with ``tle:`` or ``omm:``.

        Raises:
            SourceHalted: On a non-200 response.
            SourceUnavailable: On a transport failure, including timeouts.
            ValueError: If the OMM feed body is not a JSON array.
        """
        fetched_at = self._now()
        text = await fetcher.get_text(
            self._settings.tle_url, min_age=self.interval, key="amsat-tle"
        )
        records, report = parse_tle_text(text, source=self.name, fetched_at=fetched_at)
        skipped = [f"tle: {line}" for line in report.skipped]
        if self._settings.omm_url is not None:
            omm_text = await fetcher.get_text(
                self._settings.omm_url, min_age=self.interval, key="amsat-omm"
            )
            omm_records, omm_report = parse_omm_json(
                omm_text, source=self.name, fetched_at=fetched_at
            )
            records = records + omm_records
            skipped.extend(f"omm: {line}" for line in omm_report.skipped)
        return records, ParseReport(records=len(records), skipped=skipped)
