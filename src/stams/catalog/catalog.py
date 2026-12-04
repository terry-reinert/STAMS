"""Merged satellite view over stored element sets and transponders."""

from collections.abc import Callable

from stams.catalog.models import ElementSet, Satellite, Transponder
from stams.catalog.store import CatalogStore
from stams.config import SatelliteConfig, Settings, TransponderOverride

JE9PEL_SOURCE = "je9pel"
JE9PEL_MATCH_TOLERANCE_HZ = 5000


def apply_override(base: Transponder, override: TransponderOverride) -> Transponder:
    """Return ``base`` with every non-None override field replacing the base field."""
    changes = override.model_dump(exclude_none=True, exclude={"uuid"})
    return base.model_copy(update=changes)


def _matching_record(je9pel: Transponder, others: list[Transponder]) -> int | None:
    center = je9pel.downlink_center_hz
    if center is None:
        return None
    for index, other in enumerate(others):
        other_center = other.downlink_center_hz
        if other_center is not None and abs(other_center - center) <= JE9PEL_MATCH_TOLERANCE_HZ:
            return index
    return None


def merge_transponders(records: list[Transponder]) -> list[Transponder]:
    """Merge records from all sources for one satellite.

    Records are keyed by uuid, preferring non-JE9PEL sources. A JE9PEL record whose
    downlink center is within 5 kHz of another record fills that record's missing
    callsign and subtone and is dropped; otherwise it stays as its own transponder.
    """
    keyed: dict[str, Transponder] = {}
    for record in records:
        existing = keyed.get(record.uuid)
        if existing is None or (existing.source == JE9PEL_SOURCE != record.source):
            keyed[record.uuid] = record
    merged = [t for t in keyed.values() if t.source != JE9PEL_SOURCE]
    unmatched = []
    for record in keyed.values():
        if record.source != JE9PEL_SOURCE:
            continue
        index = _matching_record(record, merged)
        if index is None:
            unmatched.append(record)
            continue
        target = merged[index]
        merged[index] = target.model_copy(
            update={
                "callsign": target.callsign if target.callsign is not None else record.callsign,
                "subtone_hz": (
                    target.subtone_hz if target.subtone_hz is not None else record.subtone_hz
                ),
            }
        )
    return merged + unmatched


def _fallback_name(norad_id: int) -> str:
    return f"NORAD {norad_id}"


class Catalog:
    """Builds ``Satellite`` views from the store and the current settings."""

    def __init__(self, store: CatalogStore, settings_provider: Callable[[], Settings]) -> None:
        """Create a catalog.

        Args:
            store: Persistence for elements and transponders.
            settings_provider: Returns the current settings, so config edits apply live.
        """
        self._store = store
        self._settings_provider = settings_provider

    def configs(self) -> dict[int, SatelliteConfig]:
        """Return the configured satellite settings by catalog number, enabled or not."""
        return {config.norad_id: config for config in self._settings_provider().satellites}

    def _view(
        self,
        norad_id: int,
        name: str | None,
        config: SatelliteConfig,
        elements: ElementSet | None,
        records: list[Transponder],
    ) -> Satellite:
        overrides = {o.uuid: o for o in config.transponders}
        transponders = [
            apply_override(t, overrides[t.uuid]) if t.uuid in overrides else t
            for t in merge_transponders(records)
        ]
        return Satellite(
            norad_id=norad_id,
            name=name if name is not None else _fallback_name(norad_id),
            elements=elements,
            transponders=transponders,
            config=config,
        )

    async def _build(
        self, norad_id: int, names: dict[int, str], config: SatelliteConfig
    ) -> Satellite:
        return self._view(
            norad_id,
            names.get(norad_id),
            config,
            await self._store.latest_elements(norad_id),
            await self._store.transponders_for(norad_id),
        )

    async def _names(self) -> dict[int, str]:
        return dict(await self._store.known_satellites())

    async def satellite(self, norad_id: int) -> Satellite | None:
        """Return one satellite, or None if it is neither stored nor configured."""
        names = await self._names()
        config = self.configs().get(norad_id)
        if config is None and norad_id not in names:
            return None
        return await self._build(
            norad_id, names, config or SatelliteConfig(norad_id=norad_id, enabled=False)
        )

    async def enabled(self) -> list[Satellite]:
        """Return every enabled configured satellite in config order, even without elements."""
        names = await self._names()
        return [
            await self._build(config.norad_id, names, config)
            for config in self._settings_provider().satellites
            if config.enabled
        ]

    async def search(self, query: str, enabled_only: bool) -> list[Satellite]:
        """Find satellites by case-insensitive name or catalog-number match.

        Args:
            query: Text to look for in the name or the catalog number.
            enabled_only: Restrict results to satellites enabled in the config.

        Returns:
            Matches ordered by catalog number.
        """
        names = await self._names()
        configs = self.configs()
        elements = await self._store.all_latest_elements()
        transponders = await self._store.all_transponders()
        needle = query.casefold()
        found = []
        for norad_id in sorted(names.keys() | configs.keys()):
            config = configs.get(norad_id) or SatelliteConfig(norad_id=norad_id, enabled=False)
            if enabled_only and not config.enabled:
                continue
            name = names.get(norad_id, _fallback_name(norad_id))
            if needle in name.casefold() or needle in str(norad_id):
                found.append(
                    self._view(
                        norad_id,
                        names.get(norad_id),
                        config,
                        elements.get(norad_id),
                        transponders.get(norad_id, []),
                    )
                )
        return found
