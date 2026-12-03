"""Celestrak orbital element source (OMM CSV, one download per group per two hours)."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel

from stams.catalog.models import ElementSet, ParseReport
from stams.catalog.omm import parse_omm_csv
from stams.sources.base import PoliteFetcher

CELESTRAK_INTERVAL = timedelta(hours=2)


class CelestrakSettings(BaseModel):
    """Settings for the Celestrak source.

    Attributes:
        groups: Celestrak group names to download, in order.
        base_url: General-perturbations query endpoint.
    """

    groups: list[str] = ["amateur", "cubesat", "satnogs", "stations"]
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
        for group in self._settings.groups:
            url = f"{self._settings.base_url}?GROUP={group}&FORMAT=CSV"
            text = await fetcher.get_text(url, min_age=self.interval, key=f"celestrak-{group}")
            parsed, report = parse_omm_csv(text, source=self.name, fetched_at=self._now())
            records.extend(parsed)
            skipped.extend(f"{group}: {line}" for line in report.skipped)
        return records, ParseReport(records=len(records), skipped=skipped)
