"""Composition root: wires the catalog, sources, station, tracker, scheduler, and events."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiosqlite
import httpx
from pydantic import BaseModel, ValidationError

from stams import __version__
from stams.api.events import EventHub
from stams.catalog.catalog import Catalog
from stams.catalog.models import Satellite, SourceStatus
from stams.catalog.store import CatalogStore
from stams.config import (
    DEFAULT_SOURCES,
    Location,
    Settings,
    SourceConfig,
    default_settings,
    load_settings,
    save_settings,
)
from stams.db import open_db
from stams.doppler.engine import Calibration
from stams.drivers.health import DeviceHealth
from stams.drivers.rotator import AzEl
from stams.errors import ConfigError
from stams.predict.observer import LocationUnset, Observer
from stams.predict.passes import Pass, find_passes, pass_points
from stams.predict.propagate import Look, satellite_from_elements
from stams.scheduler.schedule import ScheduledPass
from stams.scheduler.scheduler import Scheduler
from stams.settings_watch import UNREADABLE, FileStamp, same_content, stamp_file, stamp_written
from stams.sources.base import ElementSource, PoliteFetcher, TransponderSource
from stams.sources.refresh import RefreshLoop
from stams.sources.registry import (
    ELEMENT_SOURCES,
    RADIOS,
    ROTATORS,
    TELEMETRY_SOURCES,
    TRANSPONDER_SOURCES,
    PluginNotFound,
    get_plugin,
    load_plugins,
    plugin_names,
)
from stams.station.station import Station
from stams.telemetry.store import TelemetryRecord, TelemetryStore
from stams.telemetry.supervisor import DecoderSupervisor
from stams.telemetry.telemetry import DecoderOut, Telemetry, build_decoders
from stams.tracker.history import PassHistory
from stams.tracker.status import ACTIVE_STATES, TrackIdle, TrackOrigin, TrackStatus
from stams.tracker.tracker import Tracker

_LOG = logging.getLogger("stams.service")

USER_AGENT = f"stams/{__version__} (+https://github.com/terry-reinert/stams)"
HTTP_TIMEOUT_S = 30.0
SETTINGS_POLL_S = 2.0
_AOS_TOLERANCE = timedelta(seconds=1)


class PassNotFound(LookupError):  # noqa: N818 - names the condition, like LocationUnset
    """The requested satellite, its elements, or the requested pass do not exist."""


class TransponderNotFound(LookupError):  # noqa: N818 - names the condition, like PassNotFound
    """The requested transponder is not one of the satellite's."""


def _with_calibration(
    settings: Settings, norad_id: int, uuid: str, down_hz: int, up_hz: int
) -> dict[str, Any]:
    """Return a settings patch setting one transponder's radio offsets.

    The satellite entry and its transponder override are created when missing; every
    other field of an existing override is kept.

    Args:
        settings: Current settings.
        norad_id: Satellite catalog number.
        uuid: Transponder uuid.
        down_hz: Receive offset in hertz.
        up_hz: Transmit offset in hertz.

    Returns:
        A patch replacing the ``satellites`` list.
    """
    satellites: list[dict[str, Any]] = [s.model_dump(mode="json") for s in settings.satellites]
    entry: dict[str, Any] | None = next((s for s in satellites if s["norad_id"] == norad_id), None)
    if entry is None:
        entry = {"norad_id": norad_id, "transponders": []}
        satellites.append(entry)
    overrides: list[dict[str, Any]] = entry["transponders"]
    override: dict[str, Any] | None = next((o for o in overrides if o["uuid"] == uuid), None)
    if override is None:
        override = {"uuid": uuid}
        overrides.append(override)
    override["cal_down_hz"] = down_hz
    override["cal_up_hz"] = up_hz
    return {"satellites": satellites}


def deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Merge ``patch`` into ``base``: dicts merge recursively, every other value replaces."""
    merged = dict(base)
    for key, value in patch.items():
        current = merged.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            merged[key] = deep_merge(current, value)
        else:
            merged[key] = value
    return merged


def changed_keys(old: Settings, new: Settings) -> list[str]:
    """Return the top-level settings keys whose values differ."""
    return [key for key in Settings.model_fields if getattr(old, key) != getattr(new, key)]


def validate_source_settings(index: int, model: type[BaseModel], raw: dict[str, Any]) -> BaseModel:
    """Validate a source's settings table, naming the offending field on failure."""
    try:
        return model.model_validate(raw)
    except ValidationError as err:
        raise ConfigError.from_validation(err, prefix=f"sources[{index}].settings") from err


def _resolve_source(index: int, name: str) -> type:
    """Load the source plugin called ``name`` from whichever source group registers it.

    Raises:
        ConfigError: The name is unknown, is registered in both source groups, or
            its plugin fails to load.
    """
    field = f"sources[{index}].name"
    groups = [
        group for group in (ELEMENT_SOURCES, TRANSPONDER_SOURCES) if name in plugin_names(group)
    ]
    if len(groups) > 1:
        msg = f"source plugin {name!r} is registered in both {groups[0]!r} and {groups[1]!r}"
        raise ConfigError.of(field, f"{msg}; a source name may belong to one group only")
    if not groups:
        known = sorted({*plugin_names(ELEMENT_SOURCES), *plugin_names(TRANSPONDER_SOURCES)})
        raise ConfigError.of(field, f"unknown source {name!r}; known: {known}")
    try:
        return get_plugin(groups[0], name)
    except PluginNotFound as err:
        raise ConfigError.of(field, str(err.args[0])) from err


def build_sources(
    settings: Settings, now: Callable[[], datetime]
) -> list[ElementSource | TransponderSource]:
    """Construct every enabled source, defaulting to the standard set when none is configured.

    Raises:
        ConfigError: A source name is unknown, is registered in both source groups, or its
            settings fail validation.
    """
    configs = settings.sources or [SourceConfig(name=name) for name in DEFAULT_SOURCES]
    sources: list[ElementSource | TransponderSource] = []
    for index, config in enumerate(configs):
        if not config.enabled:
            continue
        cls: Any = _resolve_source(index, config.name)
        parsed = validate_source_settings(index, cls.settings_model, config.settings)
        sources.append(cls(parsed, now=now))
    return sources


@dataclass(frozen=True)
class PreparedSettings:
    """Validated settings with the station and sources built from them, none started.

    Attributes:
        settings: The settings.
        station: Supervisors for every configured device, not connected.
        sources: Every enabled source, not running.
        decoders: Supervisors for every configured decoder, not connected.
    """

    settings: Settings
    station: Station
    sources: list[ElementSource | TransponderSource]
    decoders: list[DecoderSupervisor]


def prepare_settings(settings: Settings, now: Callable[[], datetime]) -> PreparedSettings:
    """Build what ``settings`` describe without connecting a device or fetching anything.

    Args:
        settings: Settings that passed schema validation.
        now: Clock handed to every source.

    Returns:
        The settings with a station and sources built from them, none started.

    Raises:
        ConfigError: A device, source, or decoder is unknown, its settings fail
            validation, or a device reference dangles.
    """
    station = Station(lambda: settings, load_plugins(RADIOS), load_plugins(ROTATORS))
    decoders = build_decoders(settings, load_plugins(TELEMETRY_SOURCES))
    return PreparedSettings(settings, station, build_sources(settings, now), decoders)


def observer_for(location: Location | None) -> Observer | None:
    """Return the observer at ``location``, or None while the location is unset."""
    return None if location is None else Observer.from_location(location)


class Service:
    """Owns the database, catalog, sources, station, tracker, scheduler, and event hub.

    One service serves one data directory. The scheduler predicts again whenever the
    location, the satellites, the scheduler settings, or the catalog change.

    Attributes:
        settings: Current validated settings; replaced on every update.
        store: Catalog persistence.
        catalog: Merged satellite view.
        station: Devices and role selection.
        refresh: Source refresh loop.
        observer: Ground observer for the configured location; None while it is unset.
        events: Hub that delivers service events to subscribers.
        http_client: Shared HTTP client used by every source.
    """

    settings: Settings
    store: CatalogStore
    catalog: Catalog
    refresh: RefreshLoop
    observer: Observer | None
    _fetcher: PoliteFetcher
    http_client: httpx.AsyncClient

    def __init__(  # noqa: PLR0913 - keyword-only injected clocks and sleeps for tests
        self,
        data_dir: Path,
        *,
        settings_path: Path | None = None,
        http_client: httpx.AsyncClient | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        tracker_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        scheduler_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """Create a stopped service.

        Args:
            data_dir: Directory holding the database, cache, and default settings file.
            settings_path: Settings file; defaults to ``stams.toml`` inside ``data_dir``.
            http_client: Client shared by sources. When omitted the service builds one
                and closes it on ``stop``; an injected client is never closed.
            now: Clock returning the current UTC time.
            tracker_sleep: Awaitable sleep the tracker waits on between ticks.
            scheduler_sleep: Awaitable sleep the scheduler waits on between ticks.
        """
        self._data_dir = data_dir
        self._settings_path = settings_path or data_dir / "stams.toml"
        self._injected_client = http_client
        self._now = now
        self._tracker_sleep = tracker_sleep
        self._scheduler_sleep = scheduler_sleep
        self.events = EventHub()
        self._db: aiosqlite.Connection | None = None
        self._station: Station | None = None
        self._history_db: aiosqlite.Connection | None = None
        self._history: PassHistory | None = None
        self._tracker: Tracker | None = None
        self._scheduler: Scheduler | None = None
        self._telemetry: Telemetry | None = None
        self._refresh_task: asyncio.Task[None] | None = None
        self._watch_task: asyncio.Task[None] | None = None
        self._owns_client = False
        self._update_lock = asyncio.Lock()
        self._started = False
        self._file_stamp: FileStamp | None = None
        self._seen_stamp: FileStamp | None = None

    @property
    def settings_path(self) -> Path:
        """The settings file this service reads, writes, and watches."""
        return self._settings_path

    def _require_started(self) -> None:
        if not self._started:
            raise RuntimeError("service not started")

    async def start(self) -> None:
        """Load settings, open the databases, and start every part of the service.

        The station, tracker, refresh loop, scheduler, decoders, and settings watcher are
        started, the decoders after the scheduler.

        A WARNING is logged when the station location is not set.

        Raises:
            ConfigError: The settings file is invalid or names an unknown source or driver.
            RuntimeError: The service is already started.
        """
        if self._started:
            raise RuntimeError("service already started")
        self._data_dir.mkdir(parents=True, exist_ok=True)
        cache_dir = self._data_dir / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        try:
            self._load_settings()
            sources = build_sources(self.settings, self._now)
            decoders = build_decoders(self.settings, load_plugins(TELEMETRY_SOURCES))
            self.observer = observer_for(self.settings.location)
            self._open_client()
            self._db = await open_db(self._data_dir / "stams.db")
            self.store = CatalogStore(self._db)
            self.catalog = Catalog(self.store, lambda: self.settings)
            self._fetcher = PoliteFetcher(cache_dir, self.http_client, USER_AGENT, now=self._now)
            self._start_refresh(sources)
            self._station = self._build_station()
            await self._station.start()
            await self._start_tracker(self._station)
            self._start_scheduler()
            await self._start_telemetry(decoders)
            self._watch_task = asyncio.create_task(self._watch_forever())
            self._started = True
        except BaseException:
            await self.stop()
            raise
        if self.settings.location is None:
            _LOG.warning("station location is not set; pass predictions are refused until it is")

    async def _start_tracker(self, station: Station) -> None:
        """Open the pass history on its own connection and build the idle tracker.

        Records left without an outcome by an earlier run are closed as aborted.
        """
        self._history_db = await open_db(self._data_dir / "stams.db")
        self._history = PassHistory(self._history_db)
        closed = await self._history.close_open("service restarted")
        if closed:
            _LOG.info("closed pass records left open by a previous run: %d", closed)
        self._tracker = Tracker(
            observer=lambda: self.observer,
            station=station,
            events=self.events,
            history=self._history,
            settings=lambda: self.settings,
            now=self._now,
            monotonic=time.monotonic,
            sleep=self._tracker_sleep,
        )

    async def _start_telemetry(self, decoders: list[DecoderSupervisor]) -> None:
        """Run the decoders over the history connection, starting the enabled ones."""
        assert self._history_db is not None
        tracker = self.tracker
        self._telemetry = Telemetry(
            decoders, TelemetryStore(self._history_db), self.events, lambda: tracker.status
        )
        self._telemetry.on_health(self._publish_decoder_health)
        await self._telemetry.start()

    def _start_scheduler(self) -> None:
        """Build the scheduler over the tracker and pass history, and start its loop."""
        self._scheduler = Scheduler(
            catalog=self.catalog,
            observer=lambda: self.observer,
            tracker=lambda: self.tracker,
            history=self.history,
            events=self.events,
            settings=lambda: self.settings,
            lock=self._update_lock,
            now=self._now,
            sleep=self._scheduler_sleep,
        )
        self._scheduler.start()

    def _load_settings(self) -> None:
        if self._settings_path.exists():
            stamp = self._stamp()
            self.settings = load_settings(self._settings_path)
        else:
            self.settings = default_settings()
            written = save_settings(self.settings, self._settings_path)
            stamp = stamp_written(self._settings_path, written)
            _LOG.info("no settings file at %s; wrote defaults", self._settings_path)
        self._file_stamp = self._seen_stamp = stamp

    def _stamp(self, previous: FileStamp | None = None) -> FileStamp | None:
        """Stamp the settings file; a file that cannot be read is a ``ConfigError``."""
        try:
            return stamp_file(self._settings_path, previous)
        except OSError as err:
            path = str(self._settings_path)
            raise ConfigError.of(path, f"cannot read settings: {err}") from err

    def _start_refresh(self, sources: list[ElementSource | TransponderSource]) -> None:
        self.refresh = RefreshLoop(
            sources, self.store, self._fetcher, now=self._now, on_status=self._publish_status
        )
        self._refresh_task = asyncio.create_task(self.refresh.run_forever())

    def _open_client(self) -> None:
        if self._injected_client is not None:
            self.http_client = self._injected_client
            return
        self.http_client = httpx.AsyncClient(
            follow_redirects=True,
            timeout=HTTP_TIMEOUT_S,
            headers={"User-Agent": USER_AGENT},
        )
        self._owns_client = True

    @property
    def station(self) -> Station:
        """The running station.

        Raises:
            RuntimeError: The service has not been started.
        """
        if self._station is None:
            raise RuntimeError("service is not started; call start() first")
        return self._station

    @property
    def tracker(self) -> Tracker:
        """The pass tracker.

        Raises:
            RuntimeError: The service has not been started.
        """
        if self._tracker is None:
            raise RuntimeError("service is not started; call start() first")
        return self._tracker

    @property
    def scheduler(self) -> Scheduler:
        """The pass scheduler.

        Raises:
            RuntimeError: The service has not been started.
        """
        if self._scheduler is None:
            raise RuntimeError("service is not started; call start() first")
        return self._scheduler

    @property
    def telemetry(self) -> Telemetry:
        """The telemetry decoders and frame filing.

        Raises:
            RuntimeError: The service has not been started.
        """
        if self._telemetry is None:
            raise RuntimeError("service is not started; call start() first")
        return self._telemetry

    @property
    def history(self) -> PassHistory:
        """The record of tracked passes.

        Raises:
            RuntimeError: The service has not been started.
        """
        if self._history is None:
            raise RuntimeError("service is not started; call start() first")
        return self._history

    @property
    def started(self) -> bool:
        """True between a successful ``start`` and the next ``stop``."""
        return self._started

    def _build_station(self) -> Station:
        station = Station(lambda: self.settings, load_plugins(RADIOS), load_plugins(ROTATORS))
        station.on_health(self._publish_health)
        return station

    def _publish_health(self, name: str, health: DeviceHealth) -> None:
        data = {"name": name, **health.model_dump(mode="json")}
        self.events.publish({"type": "device.health", "data": data})

    def _publish_decoder_health(self, name: str, health: DeviceHealth) -> None:
        data = {"name": name, **health.model_dump(mode="json")}
        self.events.publish({"type": "decoder.health", "data": data})

    def _publish_status(self, status: SourceStatus, stored: int) -> None:
        self.events.publish({"type": "source.status", "data": status.model_dump(mode="json")})
        if stored > 0:
            self.events.publish(
                {"type": "catalog.updated", "data": {"source": status.name, "records": stored}}
            )
            if self._scheduler is not None:
                self._scheduler.invalidate("catalog")

    async def stop(self) -> None:
        """Stop the decoders, scheduler, tracker, loops, and station, then close the databases.

        The decoders stop first, so no frame is written once the databases close, then the
        scheduler, so it cannot start a pass during shutdown. A running track is stopped
        with the reason ``service stopping``: aborted, or completed as ``park cut short:
        service stopping`` when it is parking. Safe to call more than once.
        Waits for a settings update in progress to finish. An injected HTTP client is left
        open.
        """
        async with self._update_lock:
            self._started = False
            try:
                try:
                    await self._stop_telemetry()
                finally:
                    await self._stop_scheduler()
                    await self._stop_tracker()
            finally:
                await self._stop_loops_and_station()

    async def _stop_scheduler(self) -> None:
        scheduler, self._scheduler = self._scheduler, None
        if scheduler is not None:
            await scheduler.stop()

    async def _stop_tracker(self) -> None:
        tracker, self._tracker = self._tracker, None
        if tracker is not None:
            await tracker.stop("service stopping")

    async def _stop_telemetry(self) -> None:
        telemetry, self._telemetry = self._telemetry, None
        if telemetry is not None:
            await telemetry.stop()

    async def _stop_loops_and_station(self) -> None:
        """Stop the watcher, refresh loop, and station, then close resources."""
        try:
            await self._stop_watch()
            await self._stop_refresh()
            station, self._station = self._station, None
            if station is not None:
                await station.stop()
        finally:
            await self._close_resources()

    async def _stop_refresh(self) -> None:
        task, self._refresh_task = self._refresh_task, None
        if task is None:
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        if not task.cancelled() and task.exception() is not None:
            _LOG.error("refresh loop ended with an error", exc_info=task.exception())

    async def _stop_watch(self) -> None:
        task, self._watch_task = self._watch_task, None
        if task is None:
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _close_resources(self) -> None:
        self._history = None
        connections = (self._history_db, self._db)
        self._history_db = self._db = None
        try:
            for db in connections:
                if db is not None:
                    await db.close()
        finally:
            if self._owns_client:
                self._owns_client = False
                await self.http_client.aclose()

    async def update_settings(self, patch: dict[str, Any]) -> Settings:
        """Merge ``patch`` into the settings, validate, persist, and apply the change.

        Equivalent to ``modify_settings`` with a builder that ignores the current settings.

        Args:
            patch: Partial settings document.

        Returns:
            The new settings.

        Raises:
            ConfigError: The merged settings, a source or driver they name, or a
                hand-edited file are invalid. Nothing is changed.
            RuntimeError: The service is not started.
        """
        return await self.modify_settings(lambda current: patch)

    async def modify_settings(self, build: Callable[[Settings], dict[str, Any]]) -> Settings:
        """Build a patch from the current settings, then validate, persist, and apply it.

        ``build`` runs under the update lock with the settings the file holds now: if
        ``stams.toml`` changed on disk since the service last read or wrote it, the file
        is reloaded first, so a patch that rebuilds a list keeps hand edits not yet
        applied. Dicts in the patch merge recursively and every other value, lists
        included, replaces the old one. Changes from both are applied to the running
        service, which restarts only the sections that changed. An exception raised by
        ``build`` propagates and nothing is changed.

        Args:
            build: Returns a partial settings document given the current settings.

        Returns:
            The new settings.

        Raises:
            ConfigError: The merged settings, a source or driver they name, or a
                hand-edited file are invalid. Nothing is changed.
            RuntimeError: The service is not started.
        """
        async with self._update_lock:
            self._require_started()
            current = self._settings_on_disk()
            prepared = prepare_settings(self._validated_merge(current, build(current)), self._now)
            written = save_settings(prepared.settings, self._settings_path)
            self._file_stamp = self._seen_stamp = stamp_written(self._settings_path, written)
            await self._apply_settings(prepared)
            return prepared.settings

    def _settings_on_disk(self) -> Settings:
        """Return the file's settings if it was edited by hand, else the loaded ones."""
        current = self._stamp(self._file_stamp)
        if current is None or same_content(current, self._file_stamp):
            return self.settings
        reloaded = load_settings(self._settings_path)
        _LOG.info("picked up external edits to %s before saving", self._settings_path)
        return reloaded

    @staticmethod
    def _validated_merge(old: Settings, patch: dict[str, Any]) -> Settings:
        merged = deep_merge(old.model_dump(mode="json"), patch)
        try:
            return Settings.model_validate(merged)
        except ValidationError as err:
            raise ConfigError.from_validation(err) from err

    async def _watch_forever(self) -> None:
        """Check the settings file every ``SETTINGS_POLL_S`` seconds until cancelled."""
        while True:
            await asyncio.sleep(SETTINGS_POLL_S)
            try:
                await self.check_settings_file()
            except Exception:
                _LOG.exception("checking %s for edits failed", self._settings_path)

    async def check_settings_file(self) -> None:
        """Reload and apply ``stams.toml`` if it was edited outside the service.

        Each version of the file is examined once. A valid edit is applied like an API
        change and announced with ``settings.changed``. An invalid edit, a missing file,
        or a file that cannot be read is logged once as an ERROR naming every refused
        field, and the running settings are kept. Does nothing while the service is
        stopped.
        """
        async with self._update_lock:
            if not self._started:
                return
            unseen, current = self._next_edit()
            if not unseen:
                return
            try:
                prepared = prepare_settings(load_settings(self._settings_path), self._now)
            except ConfigError as err:
                self._log_rejected(err)
                return
            self._file_stamp = current
            _LOG.info("applying external edits to %s", self._settings_path)
            await self._apply_settings(prepared)

    def _next_edit(self) -> tuple[bool, FileStamp | None]:
        """Return whether the file holds an edit not examined yet, and the file's stamp."""
        try:
            current = self._stamp(self._seen_stamp)
        except ConfigError as err:
            if self._seen_stamp is not UNREADABLE:
                self._log_rejected(err)
            self._seen_stamp = UNREADABLE
            return False, None
        unseen = not same_content(current, self._seen_stamp)
        self._seen_stamp = current
        return unseen and not same_content(current, self._file_stamp), current

    def _log_rejected(self, err: ConfigError) -> None:
        _LOG.error(
            "ignoring edited %s and keeping the running settings: %s", self._settings_path, err
        )

    async def _apply_settings(self, prepared: PreparedSettings) -> None:
        """Switch to ``prepared`` settings, restarting only the parts whose section changed.

        ``location`` rebuilds the observer, ``sources`` rebuilds the refresh loop, and
        ``devices`` restarts only devices whose configuration differs, first stopping a
        running track that uses any of them: its rotator, uplink, downlink, or a
        follower. ``decoders`` restarts only decoders whose configuration differs.
        ``location``, ``satellites``, and ``scheduler`` mark the scheduler's predictions
        dirty. Every other section, ``roles`` included, is read live and needs no restart.
        """
        new = prepared.settings
        changed = changed_keys(self.settings, new)
        self.settings = new
        if "location" in changed:
            self.observer = observer_for(new.location)
        if "sources" in changed:
            await self._stop_refresh()
            self._start_refresh(prepared.sources)
        if "devices" in changed:
            await self._release_replaced_devices(prepared.station)
            await self.station.replace_devices(prepared.station)
        if "decoders" in changed:
            await self.telemetry.replace_decoders(prepared.decoders)
        if self._scheduler is not None and {"location", "satellites", "scheduler"} & set(changed):
            self._scheduler.invalidate("settings")
        if changed:
            self.events.publish({"type": "settings.changed", "data": {"changed": changed}})

    async def _release_replaced_devices(self, candidate: Station) -> None:
        """Stop a running track when ``candidate`` removes or reconfigures a device it uses.

        The reason names the first replaced device's part in the track, such as
        ``uplink configuration changed``.
        """
        tracker = self._tracker
        if tracker is None:
            return
        status = tracker.status
        if status.state not in ACTIVE_STATES:
            return
        current = {s.name: s.config for s in self.station.devices}
        kept = {s.name: s.config for s in candidate.devices}
        used = [
            ("rotator", status.rotator),
            ("uplink", status.uplink),
            ("downlink", status.downlink),
            *(("follower", name) for name in status.followers),
        ]
        for part, name in used:
            if name is not None and kept.get(name) != current.get(name):
                await tracker.stop(f"{part} configuration changed")
                return

    async def retest_device(self, name: str) -> DeviceHealth:
        """Disconnect and reconnect one device, serialized with settings updates.

        Args:
            name: Configured device name.

        Returns:
            The device's health after the connect attempt.

        Raises:
            KeyError: No device has that name.
            RuntimeError: The service is not started.
        """
        async with self._update_lock:
            self._require_started()
            supervisor = self.station.supervisor(name)
            await supervisor.stop()
            await supervisor.start()
            return supervisor.health

    async def retest_decoder(self, name: str) -> DecoderOut:
        """Disconnect and reconnect one decoder, serialized with settings updates.

        A disabled decoder is not started; its disconnected ``disabled`` health is returned.

        Args:
            name: Configured decoder name.

        Returns:
            The decoder with its health once its first connect attempt has settled.

        Raises:
            KeyError: No decoder has that name.
            RuntimeError: The service is not started.
        """
        async with self._update_lock:
            self._require_started()
            supervisor = self.telemetry.supervisor(name)
            if supervisor.config.enabled:
                await supervisor.restart(self.telemetry.on_frame)
            return DecoderOut(config=supervisor.config, health=self.telemetry.health_of(supervisor))

    def decoders(self) -> list[DecoderOut]:
        """Every configured decoder with its connection health."""
        return self.telemetry.statuses()

    async def telemetry_frames(
        self, limit: int = 50, pass_id: int | None = None
    ) -> list[TelemetryRecord]:
        """Return up to ``limit`` stored frames, newest first, optionally of one pass."""
        return await self.telemetry.recent(limit, pass_id=pass_id)

    async def passes(self, horizon: timedelta | None = None) -> list[Pass]:
        """Predict passes of every enabled satellite that has elements.

        Args:
            horizon: Window length from now; defaults to the scheduler horizon setting.

        Returns:
            Passes sorted by acquisition of signal. The minimum elevation here is 0
            degrees; each satellite's ``min_elevation_deg`` is applied by the scheduler.

        Raises:
            LocationUnset: The station location is not set.
            RuntimeError: The service is not started.
        """
        self._require_started()
        observer = self.observer
        if observer is None:
            raise LocationUnset
        if horizon is None:
            horizon = timedelta(hours=self.settings.scheduler.horizon_hours)
        window = horizon
        start = self._now()
        found: list[Pass] = []
        for satellite in await self.catalog.enabled():
            if satellite.elements is None:
                continue
            found += await asyncio.to_thread(find_passes, observer, satellite, start, window, 0.0)
        return sorted(found, key=lambda p: p.aos)

    async def _find_pass(self, norad_id: int, aos: datetime | None) -> tuple[Satellite, Pass]:
        """Resolve a satellite and choose one of its passes over the scheduler horizon.

        Raises:
            LocationUnset: The station location is not set.
            PassNotFound: The satellite is unknown, has no elements, or has no matching pass.
        """
        observer = self.observer
        if observer is None:
            raise LocationUnset
        satellite = await self.catalog.satellite(norad_id)
        if satellite is None:
            raise PassNotFound(f"unknown satellite {norad_id}")
        if satellite.elements is None:
            raise PassNotFound(f"no elements for satellite {norad_id}")
        now = self._now()
        hours = self.settings.scheduler.horizon_hours
        found = await asyncio.to_thread(
            find_passes, observer, satellite, now, timedelta(hours=hours), 0.0
        )
        if aos is None:
            chosen = next((p for p in found if p.los > now), None)
            missing = f"no pass of {norad_id} in the next {hours} hours"
        else:
            chosen = next((p for p in found if abs(p.aos - aos) <= _AOS_TOLERANCE), None)
            missing = f"no pass of {norad_id} at {aos}"
        if chosen is None:
            raise PassNotFound(missing)
        return satellite, chosen

    async def pass_path(self, norad_id: int, aos: datetime | None, step_s: float) -> list[Look]:
        """Sample look angles across one pass.

        Args:
            norad_id: Satellite catalog number.
            aos: Acquisition of signal of the pass, matched within one second; None
                chooses the first pass that has not ended yet.
            step_s: Seconds between samples.

        Returns:
            Looks from AOS to LOS inclusive.

        Raises:
            PassNotFound: The satellite is unknown, has no elements, or has no such pass
                within the scheduler horizon.
            LocationUnset: The station location is not set.
        """
        satellite, p = await self._find_pass(norad_id, aos)
        observer = self.observer
        elements = satellite.elements
        if observer is None or elements is None:
            raise PassNotFound(f"no pass path for satellite {norad_id}")
        return await asyncio.to_thread(
            pass_points, observer, satellite_from_elements(elements), p, step_s
        )

    async def start_track(
        self,
        norad_id: int,
        aos: datetime | None,
        transponder: str | None = None,
        *,
        preempt: bool = False,
    ) -> TrackStatus:
        """Track one pass of a satellite with its rotator, Doppler-tuning its radios.

        Args:
            norad_id: Satellite catalog number.
            aos: Acquisition of signal of the pass, matched within one second; None
                tracks the first pass that has not ended yet.
            transponder: Uuid of the transponder to work; None for the satellite's
                default transponder.
            preempt: Stop a running track the scheduler started, with the reason
                ``preempted by operator`` (completed as ``park cut short: preempted by
                operator`` when it is parking), and start this one in its place.

        Returns:
            The tracker status after arming.

        Raises:
            PassNotFound: The satellite is unknown, has no elements, or has no such pass
                within the scheduler horizon.
            TransponderNotFound: The satellite has no transponder with that uuid.
            LocationUnset: The station location is not set.
            TrackBusy: A track is already running, and it was started by the operator or
                ``preempt`` is false.
            RuntimeError: The service is not started.
        """
        async with self._update_lock:
            self._require_started()
            satellite, p = await self._find_pass(norad_id, aos)
            if transponder is not None and all(
                t.uuid != transponder for t in satellite.transponders
            ):
                msg = f"no transponder {transponder} for satellite {norad_id}"
                raise TransponderNotFound(msg)
            running = self.tracker.status
            if (
                preempt
                and running.state in ACTIVE_STATES
                and running.origin is TrackOrigin.SCHEDULER
            ):
                await self.tracker.stop("preempted by operator")
            return await self.tracker.start(satellite, p, transponder_uuid=transponder)

    async def set_dial(self, f_down_sat_hz: int) -> TrackStatus:
        """Move the running track's satellite-frame downlink, as turning the dial would.

        The radios follow on the next tracker tick, and the reply is the status after it.

        Args:
            f_down_sat_hz: New satellite-frame downlink in hertz.

        Returns:
            The tracker status after the next tick, or as it stands when the tracker
            does not tick within two tick periods.

        Raises:
            TrackIdle: No track is running, the pass is over, or the running track tunes
                no radios.
            ConfigError: The frequency is more than 50 kHz outside the transponder's
                downlink.
            RuntimeError: The service is not started.
        """
        self.tracker.set_dial(f_down_sat_hz)
        return await self._status_after_next_tick()

    async def set_calibration(self, down_hz: int, up_hz: int) -> TrackStatus:
        """Save radio offsets for the running track's transponder and apply them now.

        The offsets are written to ``stams.toml`` as that transponder's override, so
        later passes start with them. The radios follow on the next tracker tick, and the
        reply is the status after it.

        Args:
            down_hz: Receive offset in hertz.
            up_hz: Transmit offset in hertz.

        Returns:
            The tracker status after the next tick, or as it stands when the tracker
            does not tick within two tick periods.

        Raises:
            TrackIdle: No track is running, the pass is over, or the running track tunes
                no radios; checked before anything is saved.
            ConfigError: An offset is beyond 50 kHz either way, or the settings file
                holds an invalid hand edit. Nothing is saved.
            RuntimeError: The service is not started.
        """
        tracker = self.tracker
        tracker.require_tuning()
        status = tracker.status
        norad_id, uuid = status.norad_id, status.transponder_uuid
        if norad_id is None or uuid is None:
            raise TrackIdle
        await self.modify_settings(
            lambda current: _with_calibration(current, norad_id, uuid, down_hz, up_hz)
        )
        tracker.set_calibration(Calibration(down_hz=down_hz, up_hz=up_hz))
        return await self._status_after_next_tick()

    async def _status_after_next_tick(self) -> TrackStatus:
        """Return the status once the tracker's next tick completes, waiting two periods.

        When no tick completes in that time the tracker is not ticking, and the status
        is returned as it stands.
        """
        tracker = self.tracker
        await tracker.next_tick(2 / self.settings.tick_rate_hz)
        return tracker.status

    async def stop_track(self) -> None:
        """Stop the running track, if any, and halt its rotator.

        The track is aborted, or completed as ``park cut short: stopped by operator`` when
        it is parking. Does nothing while the service is stopped or stopping.
        """
        async with self._update_lock:
            if self._tracker is not None:
                await self._tracker.stop()

    async def preposition(self, norad_id: int, aos: datetime | None) -> AzEl:
        """Point a satellite's rotator where one of its passes will rise, without tracking.

        Args:
            norad_id: Satellite catalog number.
            aos: Acquisition of signal of the pass, as for ``start_track``.

        Returns:
            The commanded position in the antenna frame.

        Raises:
            PassNotFound: The satellite is unknown, has no elements, or has no such pass.
            LocationUnset: The station location is not set.
            TrackBusy: A track is running.
            CommandRejected: No rotator serves the satellite.
            RuntimeError: The service is not started.
        """
        async with self._update_lock:
            self._require_started()
            satellite, p = await self._find_pass(norad_id, aos)
            return await self.tracker.preposition(satellite, p)

    def schedule(self) -> list[ScheduledPass]:
        """Return the scheduler's last resolved table, sorted by AOS.

        Raises:
            LocationUnset: The station location is not set.
            RuntimeError: The service is not started.
        """
        if self.observer is None:
            raise LocationUnset
        return self.scheduler.table

    async def force_pass(self, norad_id: int, aos: datetime, forced: bool) -> ScheduledPass:
        """Force a pass to be tracked, or withdraw that.

        Args:
            norad_id: Satellite catalog number.
            aos: Acquisition of signal of the pass, matched within one second.
            forced: True to force the pass, False to withdraw the force.

        Returns:
            The pass's row after resolving the table again.

        Raises:
            LocationUnset: The station location is not set.
            PassNotInTable: No row of the table matches the satellite and AOS.
            ScheduleRejected: The pass is not trackable, already started, over, or
                skipped for good.
            RuntimeError: The service is not started.
        """
        self._require_started()
        if self.observer is None:
            raise LocationUnset
        return await self.scheduler.force(norad_id, aos, forced)

    def track_status(self) -> TrackStatus:
        """Return what the tracker is doing; ``idle`` before the first track.

        Raises:
            RuntimeError: The service is not started.
        """
        return self.tracker.status
