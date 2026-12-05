"""Tests for service lifecycle, settings updates, and pass listing."""

import asyncio
import hashlib
import logging
import re
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from importlib.metadata import EntryPoint
from pathlib import Path
from typing import Any

import httpx
import pytest

from stams import __version__
from stams import service as service_module
from stams.catalog.omm import parse_omm_csv
from stams.config import (
    PttPolicy,
    Settings,
    TransponderOverride,
    default_settings,
    load_settings,
)
from stams.db import open_db
from stams.drivers.errors import CommandRejected
from stams.errors import ConfigError
from stams.predict.observer import LocationUnset
from stams.predict.passes import Pass
from stams.scheduler.schedule import ScheduledPass, ScheduleStatus
from stams.scheduler.scheduler import Scheduler, ScheduleRejected
from stams.service import PassNotFound, Service, TransponderNotFound
from stams.sources import registry
from stams.sources.registry import ELEMENT_SOURCES, TRANSPONDER_SOURCES
from stams.telemetry.supervisor import DecoderSupervisor
from stams.tracker.history import PassHistory, PassRecord
from stams.tracker.status import TrackBusy, TrackIdle, TrackOrigin, TrackState, TrackStatus
from tests.catalog.test_store import make_transponder
from tests.fake_sleep import BoundedSleep, ParkTickSleep
from tests.service_factory import parked_service
from tests.telemetry.fakes import FakeKissServer

CSV = Path(__file__).parent / "fixtures" / "celestrak_amateur_sample.csv"
FETCHED = datetime(2026, 12, 1, 20, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 2, 0, 0, tzinfo=UTC)
LOCATED = """
[location]
name = "Boulder"
latitude = 40.015
longitude = -105.27
elevation_m = 1655.0

[[satellites]]
norad_id = 25544

[[satellites]]
norad_id = 7530

[[satellites]]
norad_id = 27607
enabled = false
"""


OPEN_PASS = Pass(
    norad_id=25544,
    name="ISS (ZARYA)",
    aos=NOW,
    aos_azimuth_deg=180.0,
    max_time=NOW + timedelta(minutes=4),
    max_elevation_deg=20.0,
    max_azimuth_deg=130.0,
    los=NOW + timedelta(minutes=9),
    los_azimuth_deg=70.0,
    duration_s=540.0,
    stale=False,
    trackable=True,
    transponder_uuid=None,
)


def not_found(request: httpx.Request) -> httpx.Response:
    return httpx.Response(404)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.MockTransport(not_found)) as http:
        yield http


def make_service(data_dir: Path, client: httpx.AsyncClient) -> Service:
    return parked_service(
        data_dir, http_client=client, now=lambda: NOW, tracker_sleep=ParkTickSleep()
    )


async def test_start_creates_default_toml_when_missing(
    tmp_path: Path, client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    data_dir = tmp_path / "nested" / "data"
    service = make_service(data_dir, client)
    with caplog.at_level(logging.WARNING, logger="stams.service"):
        await service.start()
    try:
        assert load_settings(data_dir / "stams.toml") == default_settings()
        assert service.settings == default_settings()
        assert (data_dir / "stams.db").exists()
        assert (data_dir / "cache").is_dir()
        assert "location is not set" in caplog.text
    finally:
        await service.stop()


async def test_default_settings_are_stamped_from_the_written_bytes(
    tmp_path: Path, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(path: Path, previous: object = None) -> None:
        raise OSError("stamping read refused")

    monkeypatch.setattr(service_module, "stamp_file", refuse)
    service = make_service(tmp_path, client)
    await service.start()
    try:
        written = service.settings_path.read_bytes()
        assert service._file_stamp is not None
        assert service._file_stamp.sha256 == hashlib.sha256(written).hexdigest()
        assert service._seen_stamp == service._file_stamp
    finally:
        await service.stop()


async def test_start_fails_on_invalid_toml_without_rewrite(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    garbage = b"this is [not toml =\n"
    (tmp_path / "stams.toml").write_bytes(garbage)
    service = make_service(tmp_path, client)
    with pytest.raises(ConfigError):
        await service.start()
    assert (tmp_path / "stams.toml").read_bytes() == garbage


async def test_start_rejects_unknown_source_name(tmp_path: Path, client: httpx.AsyncClient) -> None:
    (tmp_path / "stams.toml").write_text(LOCATED + '\n[[sources]]\nname = "nope"\n')
    with pytest.raises(ConfigError) as excinfo:
        await make_service(tmp_path, client).start()
    assert excinfo.value.field == "sources[0].name"


async def test_start_names_a_source_plugin_that_fails_to_load(
    tmp_path: Path, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = EntryPoint("shaky", "no_such_module_xyz:Thing", ELEMENT_SOURCES)
    monkeypatch.setattr(
        registry, "entry_points", lambda *, group: [broken] if group == ELEMENT_SOURCES else []
    )
    (tmp_path / "stams.toml").write_text(LOCATED + '\n[[sources]]\nname = "shaky"\n')
    with pytest.raises(ConfigError) as excinfo:
        await make_service(tmp_path, client).start()
    assert excinfo.value.field == "sources[0].name"
    assert "'shaky'" in str(excinfo.value)
    assert "failed to load" in str(excinfo.value)


async def test_start_rejects_a_source_name_in_both_source_groups(
    tmp_path: Path, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    both = {
        group: [EntryPoint("twin", "stams.sources.je9pel:Je9pelSource", group)]
        for group in (ELEMENT_SOURCES, TRANSPONDER_SOURCES)
    }
    monkeypatch.setattr(registry, "entry_points", lambda *, group: both.get(group, []))
    (tmp_path / "stams.toml").write_text(LOCATED + '\n[[sources]]\nname = "twin"\n')
    with pytest.raises(ConfigError) as excinfo:
        await make_service(tmp_path, client).start()
    assert excinfo.value.field == "sources[0].name"
    message = str(excinfo.value)
    assert "'twin'" in message
    assert ELEMENT_SOURCES in message
    assert TRANSPONDER_SOURCES in message


async def test_start_rejects_invalid_source_settings(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    (tmp_path / "stams.toml").write_text(
        LOCATED + '\n[[sources]]\nname = "celestrak"\n[sources.settings]\ngroups = 5\n'
    )
    with pytest.raises(ConfigError) as excinfo:
        await make_service(tmp_path, client).start()
    assert excinfo.value.field.startswith("sources[0].settings")


async def test_stop_is_idempotent_and_leaves_injected_client_open(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    service = make_service(tmp_path, client)
    await service.start()
    await service.stop()
    await service.stop()
    assert not client.is_closed


async def test_service_builds_and_closes_its_own_client(tmp_path: Path) -> None:
    (tmp_path / "stams.toml").write_text(
        LOCATED + '\n[[sources]]\nname = "celestrak"\nenabled = false\n'
    )
    service = parked_service(tmp_path)
    await service.start()
    http = service.http_client
    assert http.follow_redirects
    assert http.headers["user-agent"].startswith(f"stams/{__version__} ")
    await service.stop()
    assert http.is_closed


async def test_passes_lists_enabled_satellites_sorted_by_aos(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    (tmp_path / "stams.toml").write_text(LOCATED)
    service = make_service(tmp_path, client)
    await service.start()
    try:
        elements, _ = parse_omm_csv(CSV.read_text(), "fixture", FETCHED)
        await service.store.upsert_elements(elements, source="fixture")

        passes = await service.passes()

        assert {p.norad_id for p in passes} == {25544, 7530}
        assert [p.aos for p in passes] == sorted(p.aos for p in passes)
        assert all(p.aos < NOW + timedelta(hours=48) for p in passes)
    finally:
        await service.stop()


async def test_passes_skips_satellites_without_elements(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    (tmp_path / "stams.toml").write_text(LOCATED)
    service = make_service(tmp_path, client)
    await service.start()
    try:
        assert await service.passes() == []
    finally:
        await service.stop()


async def test_update_settings_rejects_invalid_and_keeps_file(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    (tmp_path / "stams.toml").write_text(LOCATED)
    before = (tmp_path / "stams.toml").read_bytes()
    service = make_service(tmp_path, client)
    await service.start()
    try:
        original = service.settings
        queue = service.events.subscribe()
        with pytest.raises(ConfigError):
            await service.update_settings({"location": {"latitude": 95}})
        with pytest.raises(ConfigError):
            await service.update_settings({"devices": [{"name": "a", "driver": "missing"}]})
        assert (tmp_path / "stams.toml").read_bytes() == before
        assert service.settings is original
        assert queue.empty()
    finally:
        await service.stop()


async def test_update_settings_merges_saves_and_publishes(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    (tmp_path / "stams.toml").write_text(LOCATED)
    service = make_service(tmp_path, client)
    await service.start()
    try:
        queue = service.events.subscribe()
        station = service.station
        updated = await service.update_settings({"location": {"latitude": 41.0}})
        assert updated.location is not None
        assert updated.location.latitude == 41.0
        assert updated.location.name == "Boulder"
        assert service.settings is updated
        assert load_settings(tmp_path / "stams.toml") == updated
        assert service.observer is not None
        assert service.observer.topos.latitude.degrees == 41.0
        assert service.station is station
        event = queue.get_nowait()
        assert (event["type"], event["data"]) == ("settings.changed", {"changed": ["location"]})
    finally:
        await service.stop()


async def test_update_settings_keeps_hand_edits_made_while_running(
    tmp_path: Path, client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "stams.toml"
    path.write_text(LOCATED)
    service = make_service(tmp_path, client)
    await service.start()
    try:
        path.write_text('ptt_policy = "manual"\n' + LOCATED)
        queue = service.events.subscribe()
        with caplog.at_level(logging.INFO, logger="stams.service"):
            updated = await service.update_settings({"location": {"latitude": 41.0}})
        assert updated.location is not None
        assert (updated.ptt_policy, updated.location.latitude) == (PttPolicy.MANUAL, 41.0)
        assert load_settings(path) == updated
        assert "picked up external edits" in caplog.text
        assert queue.get_nowait()["data"] == {"changed": ["location", "ptt_policy"]}
    finally:
        await service.stop()


async def test_update_settings_applies_hand_edited_devices(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    path = tmp_path / "stams.toml"
    path.write_text(LOCATED)
    service = make_service(tmp_path, client)
    await service.start()
    try:
        path.write_text(LOCATED + '\n[[devices]]\nname = "r1"\ndriver = "sim"\n')
        await service.update_settings({"tick_rate_hz": 2.0})
        assert [d.name for d in service.station.devices] == ["r1"]
    finally:
        await service.stop()


async def test_update_settings_does_not_reload_its_own_writes(
    tmp_path: Path, client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "stams.toml").write_text(LOCATED)
    service = make_service(tmp_path, client)
    await service.start()
    try:
        with caplog.at_level(logging.INFO, logger="stams.service"):
            await service.update_settings({"tick_rate_hz": 2.0})
            await service.update_settings({"tick_rate_hz": 3.0})
        assert "external edits" not in caplog.text
    finally:
        await service.stop()


async def test_update_settings_refuses_invalid_hand_edit(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    path = tmp_path / "stams.toml"
    path.write_text(LOCATED)
    service = make_service(tmp_path, client)
    await service.start()
    try:
        original = service.settings
        path.write_text(LOCATED.replace("40.015", "95"))
        broken = path.read_bytes()
        with pytest.raises(ConfigError) as info:
            await service.update_settings({"tick_rate_hz": 2.0})
        assert info.value.field == "location.latitude"
        assert path.read_bytes() == broken
        assert service.settings is original
    finally:
        await service.stop()


async def test_start_refuses_a_home_outside_the_rotator_limits(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    (tmp_path / "stams.toml").write_text(
        LOCATED
        + """
[[devices]]
name = "rot"
driver = "gs232"
roles = ["rotator"]

[devices.settings]
port = "/dev/null"
az_max_deg = 360
home_az_deg = 400
"""
    )
    service = make_service(tmp_path, client)
    with pytest.raises(ConfigError) as info:
        await service.start()
    assert info.value.field == "devices[0].settings.home_az_deg"


async def test_start_twice_raises(tmp_path: Path, client: httpx.AsyncClient) -> None:
    service = make_service(tmp_path, client)
    await service.start()
    try:
        with pytest.raises(RuntimeError, match="already started"):
            await service.start()
    finally:
        await service.stop()


async def test_update_settings_before_start_raises(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    service = make_service(tmp_path, client)
    with pytest.raises(RuntimeError, match="not started"):
        await service.update_settings({"tick_rate_hz": 2.0})
    with pytest.raises(RuntimeError, match="not started"):
        await service.passes()


async def test_update_settings_after_stop_leaves_file_untouched(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    (tmp_path / "stams.toml").write_text(LOCATED)
    service = make_service(tmp_path, client)
    await service.start()
    await service.stop()
    before = (tmp_path / "stams.toml").read_bytes()
    original = service.settings
    with pytest.raises(RuntimeError, match="not started"):
        await service.update_settings({"tick_rate_hz": 2.0})
    assert (tmp_path / "stams.toml").read_bytes() == before
    assert service.settings is original


async def test_device_health_changes_are_published(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    (tmp_path / "stams.toml").write_text(LOCATED)
    service = make_service(tmp_path, client)
    await service.start()
    try:
        await service.update_settings({"devices": [{"name": "sim", "driver": "sim"}]})
        queue = service.events.subscribe()
        await service.station.supervisor("sim").stop()
        event = queue.get_nowait()
        assert event["type"] == "device.health"
        assert event["data"]["name"] == "sim"
        assert event["data"]["state"] == "disconnected"
    finally:
        await service.stop()


async def test_retest_device_reconnects_and_reports_health(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    (tmp_path / "stams.toml").write_text(LOCATED)
    service = make_service(tmp_path, client)
    await service.start()
    try:
        await service.update_settings({"devices": [{"name": "sim", "driver": "sim"}]})
        health = await service.retest_device("sim")
        assert health.state.value == "connected"
        with pytest.raises(KeyError):
            await service.retest_device("nope")
    finally:
        await service.stop()


TWO_DEVICES = (
    LOCATED
    + """
[[devices]]
name = "a"
driver = "sim"
roles = ["uplink", "downlink"]

[[devices]]
name = "b"
driver = "sim"
roles = ["rotator"]

[[sources]]
name = "celestrak"
enabled = false
"""
)


def drain(queue: asyncio.Queue[dict[str, Any]]) -> list[dict[str, Any]]:
    return [queue.get_nowait() for _ in range(queue.qsize())]


def restarted(events: list[dict[str, Any]]) -> set[str]:
    return {e["data"]["name"] for e in events if e["type"] == "device.health"}


@pytest.fixture
async def two_devices(tmp_path: Path, client: httpx.AsyncClient) -> AsyncIterator[Service]:
    (tmp_path / "stams.toml").write_text(TWO_DEVICES)
    service = make_service(tmp_path, client)
    await service.start()
    try:
        yield service
    finally:
        await service.stop()


async def test_start_without_location_has_no_observer_and_refuses_passes(
    tmp_path: Path, client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "stams.toml").write_text('ptt_policy = "never"\n')
    service = make_service(tmp_path, client)
    with caplog.at_level(logging.WARNING, logger="stams.service"):
        await service.start()
    try:
        assert service.settings.location is None
        assert service.observer is None
        own = [r.levelname for r in caplog.records if r.name == "stams.service"]
        assert own == ["WARNING"]
        assert "location is not set" in caplog.text
        with pytest.raises(LocationUnset, match="location is not set"):
            await service.passes()
    finally:
        await service.stop()


async def test_setting_the_location_builds_the_observer_and_allows_passes(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    service = make_service(tmp_path, client)
    await service.start()
    try:
        location = {"name": "Boulder", "latitude": 40.0, "longitude": -105.0, "elevation_m": 0}
        await service.update_settings({"location": location})
        assert service.observer is not None
        assert service.observer.name == "Boulder"
        assert await service.passes() == []
    finally:
        await service.stop()


async def test_changing_one_device_restarts_only_that_device(two_devices: Service) -> None:
    service = two_devices
    kept = service.station.supervisor("a")
    queue = service.events.subscribe()
    devices = [d.model_dump(mode="json") for d in service.settings.devices]
    devices[1]["settings"] = {"slew_deg_s": 3.0}
    await service.update_settings({"devices": devices})
    assert restarted(drain(queue)) == {"b"}
    assert service.station.supervisor("a") is kept
    assert service.station.supervisor("b").config.settings == {"slew_deg_s": 3.0}


async def test_adding_and_removing_devices_touches_only_those_devices(
    two_devices: Service,
) -> None:
    service = two_devices
    queue = service.events.subscribe()
    devices = [d.model_dump(mode="json") for d in service.settings.devices]
    await service.update_settings({"devices": [*devices, {"name": "c", "driver": "sim"}]})
    assert restarted(drain(queue)) == {"c"}
    await service.update_settings({"devices": devices[:1]})
    assert restarted(drain(queue)) == {"b", "c"}
    assert [d.name for d in service.station.devices] == ["a"]
    assert service.station.supervisor("a").health.state.value == "connected"


async def test_roles_change_restarts_no_device(two_devices: Service) -> None:
    service = two_devices
    queue = service.events.subscribe()
    await service.update_settings({"roles": {"preference": {"uplink": ["a"], "rotator": ["b"]}}})
    events = drain(queue)
    assert restarted(events) == set()
    assert [e["data"] for e in events] == [{"changed": ["roles"]}]


async def test_sources_change_rebuilds_the_refresh_loop(two_devices: Service) -> None:
    service = two_devices
    with pytest.raises(KeyError):
        await service.refresh.refresh_now("celestrak")
    queue = service.events.subscribe()
    await service.update_settings({"sources": [{"name": "celestrak"}]})
    await service.refresh.refresh_now("celestrak")
    events = drain(queue)
    assert {"changed": ["sources"]} in [e["data"] for e in events]
    assert any(e["type"] == "source.status" for e in events)
    assert restarted(events) == set()


async def test_invalid_source_change_is_refused_before_saving(two_devices: Service) -> None:
    service = two_devices
    path = service.settings_path
    before = path.read_bytes()
    with pytest.raises(ConfigError) as excinfo:
        await service.update_settings({"sources": [{"name": "nope"}]})
    assert excinfo.value.field == "sources[0].name"
    assert path.read_bytes() == before


async def test_external_edit_is_applied_and_published(two_devices: Service) -> None:
    service = two_devices
    queue = service.events.subscribe()
    service.settings_path.write_text('ptt_policy = "manual"\n' + TWO_DEVICES)
    await service.check_settings_file()
    assert service.settings.ptt_policy is PttPolicy.MANUAL
    assert [e["data"] for e in drain(queue)] == [{"changed": ["ptt_policy"]}]
    await service.check_settings_file()
    assert queue.empty()


async def test_external_device_edit_restarts_only_changed_devices(two_devices: Service) -> None:
    service = two_devices
    queue = service.events.subscribe()
    edited = TWO_DEVICES.replace('name = "b"\ndriver = "sim"', 'name = "b2"\ndriver = "sim"')
    service.settings_path.write_text(edited)
    await service.check_settings_file()
    assert restarted(drain(queue)) == {"b", "b2"}
    assert [d.name for d in service.station.devices] == ["a", "b2"]


async def test_invalid_external_edit_logs_once_and_keeps_running_settings(
    two_devices: Service, caplog: pytest.LogCaptureFixture
) -> None:
    service = two_devices
    original = service.settings
    queue = service.events.subscribe()
    service.settings_path.write_text(TWO_DEVICES.replace("40.015", "95"))
    with caplog.at_level(logging.ERROR, logger="stams.service"):
        await service.check_settings_file()
        await service.check_settings_file()
    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert len(errors) == 1
    assert "location.latitude" in errors[0].getMessage()
    assert service.settings is original
    assert queue.empty()


async def test_deleted_settings_file_logs_once_and_keeps_running_settings(
    two_devices: Service, caplog: pytest.LogCaptureFixture
) -> None:
    service = two_devices
    original = service.settings
    service.settings_path.unlink()
    with caplog.at_level(logging.ERROR, logger="stams.service"):
        await service.check_settings_file()
        await service.check_settings_file()
    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert len(errors) == 1
    assert str(service.settings_path) in errors[0].getMessage()
    assert service.settings is original


async def test_own_writes_are_not_reloaded_by_the_watcher(two_devices: Service) -> None:
    service = two_devices
    await service.update_settings({"tick_rate_hz": 2.0})
    queue = service.events.subscribe()
    await service.check_settings_file()
    assert queue.empty()


async def test_touch_without_content_change_is_not_a_change(two_devices: Service) -> None:
    service = two_devices
    queue = service.events.subscribe()
    service.settings_path.write_bytes(service.settings_path.read_bytes())
    await service.check_settings_file()
    assert queue.empty()


async def test_watcher_task_polls_the_file_while_running(
    tmp_path: Path, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service_module, "SETTINGS_POLL_S", 0)
    (tmp_path / "stams.toml").write_text(TWO_DEVICES)
    service = make_service(tmp_path, client)
    await service.start()
    try:
        queue = service.events.subscribe()
        service.settings_path.write_text("tick_rate_hz = 4.0\n" + TWO_DEVICES)
        changes: list[dict[str, Any]] = []
        for _ in range(100):
            await asyncio.sleep(0)
            changes = [e["data"] for e in drain(queue) if e["type"] == "settings.changed"]
            if changes:
                break
        assert changes == [{"changed": ["tick_rate_hz"]}]
    finally:
        await service.stop()
    assert service.settings.tick_rate_hz == 4.0


def test_settings_poll_interval_is_two_seconds() -> None:
    assert service_module.SETTINGS_POLL_S == 2.0


def refuse_reading(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    real = Path.read_bytes

    def read_bytes(self: Path) -> bytes:
        if self == path:
            raise PermissionError(f"permission denied: {self}")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)


async def test_unreadable_file_logs_once_and_keeps_running_settings(
    two_devices: Service, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = two_devices
    original = service.settings
    service.settings_path.write_text('ptt_policy = "manual"\n' + TWO_DEVICES)
    refuse_reading(monkeypatch, service.settings_path)
    with caplog.at_level(logging.ERROR, logger="stams.service"):
        await service.check_settings_file()
        await service.check_settings_file()
    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert len(errors) == 1
    assert "permission denied" in errors[0].getMessage()
    assert errors[0].exc_info is None
    assert service.settings is original
    monkeypatch.undo()
    await service.check_settings_file()
    assert service.settings.ptt_policy is PttPolicy.MANUAL


async def test_unreadable_file_refuses_an_api_change_naming_the_path(
    two_devices: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = two_devices
    service.settings_path.write_text('ptt_policy = "manual"\n' + TWO_DEVICES)
    refuse_reading(monkeypatch, service.settings_path)
    with pytest.raises(ConfigError) as excinfo:
        await service.update_settings({"tick_rate_hz": 2.0})
    assert excinfo.value.field == str(service.settings_path)
    assert "permission denied" in excinfo.value.message


async def test_modify_settings_builds_on_hand_edits_not_seen_yet(two_devices: Service) -> None:
    service = two_devices
    service.settings_path.write_text(
        TWO_DEVICES.replace(
            "[[sources]]", '[[devices]]\nname = "hand"\ndriver = "sim"\n\n[[sources]]'
        )
    )

    def add_device(current: Settings) -> dict[str, Any]:
        devices = [d.model_dump(mode="json") for d in current.devices]
        return {"devices": [*devices, {"name": "api", "driver": "sim"}]}

    await service.modify_settings(add_device)
    saved = load_settings(service.settings_path)
    assert [d.name for d in saved.devices] == ["a", "b", "hand", "api"]
    assert saved == service.settings


def after_saving(monkeypatch: pytest.MonkeyPatch, action: Any) -> None:
    real = service_module.save_settings

    def save_then_act(settings: Settings, path: Path) -> bytes:
        written = real(settings, path)
        action()
        return written

    monkeypatch.setattr(service_module, "save_settings", save_then_act)


async def test_unreadable_file_right_after_a_save_does_not_fail_the_write(
    two_devices: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = two_devices
    after_saving(monkeypatch, lambda: refuse_reading(monkeypatch, service.settings_path))
    updated = await service.update_settings({"tick_rate_hz": 2.0})
    monkeypatch.undo()
    assert updated.tick_rate_hz == 2.0
    assert service.settings.tick_rate_hz == 2.0
    assert load_settings(service.settings_path).tick_rate_hz == 2.0
    queue = service.events.subscribe()
    await service.check_settings_file()
    assert queue.empty()


async def test_external_write_right_after_a_save_is_not_recorded_as_the_services_own(
    two_devices: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = two_devices
    edit = 'ptt_policy = "manual"\n' + TWO_DEVICES

    after_saving(monkeypatch, lambda: service.settings_path.write_text(edit))
    await service.update_settings({"tick_rate_hz": 2.0})
    monkeypatch.undo()
    await service.check_settings_file()
    assert service.settings.ptt_policy is PttPolicy.MANUAL


async def load_elements(service: Service) -> None:
    elements, _ = parse_omm_csv(CSV.read_text(), "fixture", FETCHED)
    await service.store.upsert_elements(elements, source="fixture")


async def iss_passes(service: Service) -> list[Pass]:
    return [p for p in await service.passes() if p.norad_id == 25544]


async def recorded(data_dir: Path) -> list[PassRecord]:
    db = await open_db(data_dir / "stams.db")
    try:
        return await PassHistory(db).recent()
    finally:
        await db.close()


async def test_start_closes_passes_left_open_by_a_previous_run(
    tmp_path: Path, client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    db = await open_db(tmp_path / "stams.db")
    try:
        history = PassHistory(db)
        finished = await history.start(OPEN_PASS, {}, transponder_uuid=None)
        await history.finish(finished, "completed", "parked", 1, retune_count=None)
        left_open = await history.start(OPEN_PASS, {"rotator": "b"}, transponder_uuid=None)
    finally:
        await db.close()
    service = make_service(tmp_path, client)
    with caplog.at_level(logging.INFO, logger="stams.service"):
        await service.start()
    try:
        records = {r.id: r for r in await service.history.recent()}
    finally:
        await service.stop()
    assert (records[left_open].outcome, records[left_open].outcome_reason) == (
        "aborted",
        "service restarted",
    )
    assert records[finished].outcome_reason == "parked"
    assert "closed pass records left open by a previous run: 1" in caplog.text


async def test_start_logs_nothing_when_no_pass_was_left_open(
    tmp_path: Path, client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    service = make_service(tmp_path, client)
    with caplog.at_level(logging.INFO, logger="stams.service"):
        await service.start()
    await service.stop()
    assert "left open" not in caplog.text


async def test_track_status_is_idle_before_any_track(two_devices: Service) -> None:
    status = two_devices.track_status()
    assert status.state is TrackState.IDLE
    assert status.norad_id is None


async def test_start_track_arms_the_first_pass_with_the_rotator(two_devices: Service) -> None:
    service = two_devices
    await load_elements(service)
    first = (await iss_passes(service))[0]

    status = await service.start_track(25544, None)

    assert status.state is TrackState.ARMED
    assert (status.norad_id, status.aos, status.rotator) == (25544, first.aos, "b")
    assert service.track_status().state is TrackState.ARMED
    await service.stop_track()
    stopped = service.track_status()
    assert (stopped.state, stopped.reason) == (TrackState.ABORTED, "stopped by operator")
    [record] = await service.history.recent()
    assert (record.norad_id, record.outcome, record.devices) == (25544, "aborted", {"rotator": "b"})


async def start_scheduler_track(service: Service) -> tuple[Pass, Pass]:
    await load_elements(service)
    first, second = (await iss_passes(service))[:2]
    satellite = await service.catalog.satellite(first.norad_id)
    assert satellite is not None
    await service.tracker.start(satellite, first, origin=TrackOrigin.SCHEDULER)
    return first, second


async def test_preempt_stops_a_scheduler_track_and_starts_the_new_one(
    two_devices: Service,
) -> None:
    _, second = await start_scheduler_track(two_devices)
    status = await two_devices.start_track(second.norad_id, second.aos, preempt=True)
    assert (status.aos, status.origin) == (second.aos, TrackOrigin.MANUAL)
    records = await two_devices.history.recent()
    assert (records[-1].outcome, records[-1].outcome_reason) == ("aborted", "preempted by operator")


async def test_preempt_never_cuts_a_manual_track(two_devices: Service) -> None:
    await load_elements(two_devices)
    first, second = (await iss_passes(two_devices))[:2]
    await two_devices.start_track(first.norad_id, first.aos)
    with pytest.raises(TrackBusy):
        await two_devices.start_track(second.norad_id, second.aos, preempt=True)


async def test_start_without_preempt_still_refuses_a_scheduler_track(
    two_devices: Service,
) -> None:
    _, second = await start_scheduler_track(two_devices)
    with pytest.raises(TrackBusy):
        await two_devices.start_track(second.norad_id, second.aos, preempt=False)


async def test_stop_track_without_a_track_does_nothing(two_devices: Service) -> None:
    await two_devices.stop_track()
    assert two_devices.track_status().state is TrackState.IDLE


async def test_start_track_chooses_the_pass_within_a_second_of_the_requested_aos(
    two_devices: Service,
) -> None:
    service = two_devices
    await load_elements(service)
    second = (await iss_passes(service))[1]

    status = await service.start_track(25544, second.aos + timedelta(milliseconds=900))

    assert status.aos == second.aos


async def test_start_track_refuses_an_aos_without_a_pass(two_devices: Service) -> None:
    service = two_devices
    await load_elements(service)
    first = (await iss_passes(service))[0]
    aos = first.aos + timedelta(seconds=2)
    with pytest.raises(PassNotFound, match=re.escape(f"no pass of 25544 at {aos}")):
        await service.start_track(25544, aos)
    assert service.track_status().state is TrackState.IDLE


async def test_start_track_refuses_an_unknown_satellite(two_devices: Service) -> None:
    with pytest.raises(PassNotFound, match="unknown satellite 99999"):
        await two_devices.start_track(99999, None)


async def test_start_track_refuses_a_satellite_without_elements(two_devices: Service) -> None:
    with pytest.raises(PassNotFound, match="no elements for satellite 25544"):
        await two_devices.start_track(25544, None)


async def test_start_track_refuses_a_second_track(two_devices: Service) -> None:
    await load_elements(two_devices)
    await two_devices.start_track(25544, None)
    with pytest.raises(TrackBusy):
        await two_devices.start_track(7530, None)


async def test_start_track_without_location_raises(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    service = make_service(tmp_path, client)
    await service.start()
    try:
        with pytest.raises(LocationUnset):
            await service.start_track(25544, None)
    finally:
        await service.stop()


async def test_preposition_points_the_rotator_at_the_aos_azimuth(two_devices: Service) -> None:
    service = two_devices
    await load_elements(service)
    first = (await iss_passes(service))[0]

    target = await service.preposition(25544, None)

    assert target.elevation_deg == 0
    assert target.azimuth_deg == pytest.approx(first.aos_azimuth_deg % 360, abs=0.5)
    assert service.track_status().state is TrackState.IDLE


async def test_preposition_without_a_rotator_is_refused(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    (tmp_path / "stams.toml").write_text(LOCATED)
    service = make_service(tmp_path, client)
    await service.start()
    try:
        await load_elements(service)
        with pytest.raises(CommandRejected, match="no rotator for satellite"):
            await service.preposition(25544, None)
    finally:
        await service.stop()


async def test_stopping_the_service_aborts_a_running_track(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    (tmp_path / "stams.toml").write_text(TWO_DEVICES)
    service = make_service(tmp_path, client)
    await service.start()
    try:
        await load_elements(service)
        await service.start_track(25544, None)
    finally:
        await service.stop()
    [record] = await recorded(tmp_path)
    assert (record.outcome, record.outcome_reason) == ("aborted", "service stopping")


async def test_changing_the_tracks_rotator_stops_the_track(two_devices: Service) -> None:
    service = two_devices
    await load_elements(service)
    await service.start_track(25544, None)
    devices = [d.model_dump(mode="json") for d in service.settings.devices]
    devices[1]["az_offset_deg"] = 5.0

    await service.update_settings({"devices": devices})

    status = service.track_status()
    assert (status.state, status.reason) == (TrackState.ABORTED, "rotator configuration changed")


RADIO_DEVICES = TWO_DEVICES.replace(
    "[[sources]]",
    """[[devices]]
name = "c"
driver = "sim"
roles = ["downlink"]

[[devices]]
name = "d"
driver = "sim"
roles = ["uplink"]

[devices.settings]
coverage_mhz = [[1.8, 30.0]]

[[sources]]""",
)


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("a", "uplink configuration changed"),
        ("c", "follower configuration changed"),
        ("d", None),
    ],
)
async def test_changing_a_radio_of_the_track_stops_it(
    tmp_path: Path, client: httpx.AsyncClient, name: str, reason: str | None
) -> None:
    service, _ = await tracking_iss(tmp_path, client, RADIO_DEVICES)
    try:
        status = await service.start_track(25544, None)
        assert (status.uplink, status.downlink, status.followers) == ("a", "a", ["c"])
        devices = [d.model_dump(mode="json") for d in service.settings.devices]
        changed = next(d for d in devices if d["name"] == name)
        changed["settings"]["full_duplex"] = False

        await service.update_settings({"devices": devices})

        status = service.track_status()
        if reason is None:
            assert (status.state, status.reason) == (TrackState.ARMED, None)
        else:
            assert (status.state, status.reason) == (TrackState.ABORTED, reason)
    finally:
        await service.stop()


async def test_removing_the_tracks_follower_stops_the_track(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    service, _ = await tracking_iss(tmp_path, client, RADIO_DEVICES)
    try:
        await service.start_track(25544, None)
        devices = [d.model_dump(mode="json") for d in service.settings.devices]

        await service.update_settings({"devices": [d for d in devices if d["name"] != "c"]})

        assert service.track_status().reason == "follower configuration changed"
    finally:
        await service.stop()


async def test_removing_the_tracks_rotator_stops_the_track(two_devices: Service) -> None:
    service = two_devices
    await load_elements(service)
    await service.start_track(25544, None)
    devices = [d.model_dump(mode="json") for d in service.settings.devices]

    await service.update_settings({"devices": devices[:1]})

    assert service.track_status().reason == "rotator configuration changed"


async def test_changing_another_device_keeps_the_track(two_devices: Service) -> None:
    service = two_devices
    await load_elements(service)
    await service.start_track(25544, None)
    devices = [d.model_dump(mode="json") for d in service.settings.devices]
    devices[0]["settings"] = {"full_duplex": False}

    await service.update_settings({"devices": devices})

    assert service.track_status().state is TrackState.ARMED


async def started_at(
    data_dir: Path,
    client: httpx.AsyncClient,
    now: datetime,
    toml: str,
    sleep: Callable[[float], Awaitable[None]] | None = None,
) -> Service:
    data_dir.mkdir(exist_ok=True)
    (data_dir / "stams.toml").write_text(toml)
    service = parked_service(
        data_dir, http_client=client, now=lambda: now, tracker_sleep=sleep or ParkTickSleep()
    )
    await service.start()
    await load_elements(service)
    return service


async def test_start_track_takes_a_pass_already_in_progress(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    service = await started_at(tmp_path, client, NOW, TWO_DEVICES)
    try:
        first = (await iss_passes(service))[0]
    finally:
        await service.stop()
    during = first.aos + timedelta(minutes=2)
    sleep = BoundedSleep(ticks=1)
    service = await started_at(tmp_path / "during", client, during, TWO_DEVICES, sleep)
    try:
        status = await service.start_track(25544, None)
        assert status.aos is not None
        assert abs(status.aos - first.aos) < timedelta(seconds=1)
        while sleep.calls < 2:
            await asyncio.sleep(0)
        tracking = service.track_status()
        assert tracking.state is TrackState.TRACKING
        assert tracking.commanded is not None
    finally:
        await service.stop()


async def test_start_track_without_a_pass_in_the_horizon_names_the_horizon(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    toml = TWO_DEVICES + "\n[scheduler]\nhorizon_hours = 1\n"
    service = await started_at(tmp_path, client, NOW + timedelta(minutes=53), toml)
    try:
        with pytest.raises(PassNotFound, match="no pass of 25544 in the next 1 hours"):
            await service.start_track(25544, None)
    finally:
        await service.stop()


async def test_service_stop_finishes_when_the_tracker_stop_fails(
    tmp_path: Path, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "stams.toml").write_text(TWO_DEVICES)
    service = make_service(tmp_path, client)
    await service.start()
    station = service.station

    async def broken(reason: str = "") -> None:
        raise RuntimeError("tracker stop failed")

    monkeypatch.setattr(service.tracker, "stop", broken)
    with pytest.raises(RuntimeError, match="tracker stop failed"):
        await service.stop()
    assert not service.started
    assert all(s.health.state.value == "disconnected" for s in station.devices)
    with pytest.raises(RuntimeError, match="not started"):
        _ = service.history


async def test_stop_track_racing_service_stop_does_nothing(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    (tmp_path / "stams.toml").write_text(TWO_DEVICES)
    service = make_service(tmp_path, client)
    await service.start()
    await load_elements(service)
    await service.start_track(25544, None)

    await asyncio.gather(service.stop(), service.stop_track())
    await service.stop_track()

    [record] = await recorded(tmp_path)
    assert record.outcome_reason == "service stopping"


FO_29 = 24278


async def ticking_until_done(service: Service, call: Awaitable[TrackStatus]) -> TrackStatus:
    """Await ``call`` while ticking the tracker, as its run loop would."""
    task = asyncio.ensure_future(call)
    while not task.done():
        await service.tracker.tick()
        await asyncio.sleep(0)
    return await task


async def tracking_iss(
    tmp_path: Path,
    client: httpx.AsyncClient,
    toml: str = TWO_DEVICES,
) -> tuple[Service, list[str]]:
    """Start a service two minutes into the first ISS pass, with two ISS transponders."""
    service = await started_at(tmp_path, client, NOW, toml)
    try:
        first = (await iss_passes(service))[0]
    finally:
        await service.stop()
    service = await started_at(tmp_path / "during", client, first.aos + timedelta(minutes=2), toml)
    uuids = ["t-1", "t-2"]
    await service.store.upsert_transponders(
        [make_transponder(uuid) for uuid in uuids], source="catalog-a"
    )
    return service, uuids


async def test_start_track_works_the_named_transponder(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    service, uuids = await tracking_iss(tmp_path, client)
    try:
        status = await service.start_track(25544, None, transponder=uuids[1])
        assert (status.transponder_uuid, status.downlink, status.uplink) == (uuids[1], "a", "a")
        [record] = await service.history.recent()
        assert record.transponder_uuid == uuids[1]
    finally:
        await service.stop()


async def test_start_track_refuses_an_unknown_transponder(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    service, _ = await tracking_iss(tmp_path, client)
    try:
        with pytest.raises(TransponderNotFound, match="no transponder nope for satellite 25544"):
            await service.start_track(25544, None, transponder="nope")
        assert service.track_status().state is TrackState.IDLE
    finally:
        await service.stop()


async def test_set_dial_replies_with_the_retuned_radio_frequencies(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    service, _ = await tracking_iss(tmp_path, client)
    try:
        await service.start_track(25544, None)
        await service.tracker.tick()
        before = service.track_status()
        assert before.f_down_sat is not None and before.f_down_radio is not None

        status = await ticking_until_done(service, service.set_dial(before.f_down_sat + 1000))

        assert status.f_down_sat == before.f_down_sat + 1000
        assert status.f_down_radio != before.f_down_radio
        assert status == service.track_status()
    finally:
        await service.stop()


async def test_set_dial_replies_at_once_when_no_tick_completes(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    service, _ = await tracking_iss(tmp_path, client)
    try:
        await service.start_track(25544, None)
        await service.tracker.tick()
        centre = service.track_status().f_down_sat
        assert centre is not None

        status = await service.set_dial(centre + 1000)

        assert status.f_down_sat == centre
    finally:
        await service.stop()


async def test_set_dial_outside_the_transponder_is_refused(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    service, _ = await tracking_iss(tmp_path, client)
    try:
        await service.start_track(25544, None)
        await service.tracker.tick()
        centre = service.track_status().f_down_sat
        assert centre is not None
        with pytest.raises(ConfigError) as info:
            await service.set_dial(centre + 10_000_000)
        assert info.value.field == "body.f_down_sat_hz"
        await service.tracker.tick()
        assert service.track_status().f_down_sat == centre
    finally:
        await service.stop()


async def test_set_calibration_beyond_50_khz_saves_nothing(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    service, uuids = await tracking_iss(tmp_path, client)
    try:
        await service.start_track(25544, None, transponder=uuids[1])
        before = service.settings_path.read_bytes()
        with pytest.raises(ConfigError, match="cal_down_hz"):
            await service.set_calibration(50_001, 0)
        assert service.settings_path.read_bytes() == before
    finally:
        await service.stop()


async def test_set_dial_without_a_track_is_refused(two_devices: Service) -> None:
    with pytest.raises(TrackIdle, match="no track is running"):
        await two_devices.set_dial(435_800_000)


async def test_set_calibration_persists_an_override_and_applies_it_live(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    service, uuids = await tracking_iss(tmp_path, client)
    try:
        await service.start_track(25544, None, transponder=uuids[1])
        await service.tracker.tick()
        before = service.track_status()
        assert before.f_down_radio is not None and before.f_up_radio is not None

        after = await ticking_until_done(service, service.set_calibration(700, -600))

        assert after.f_down_radio == before.f_down_radio + 700
        assert after.f_up_radio == before.f_up_radio - 600
        [iss] = [s for s in load_settings(service.settings_path).satellites if s.norad_id == 25544]
        assert iss.transponders == [
            TransponderOverride(uuid=uuids[1], cal_down_hz=700, cal_up_hz=-600)
        ]
        assert (iss.cal_down_hz, iss.cal_up_hz) == (0, 0)
    finally:
        await service.stop()


async def test_set_calibration_keeps_the_rest_of_an_existing_override(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    toml = TWO_DEVICES.replace(
        "norad_id = 25544\n",
        'norad_id = 25544\n\n[[satellites.transponders]]\nuuid = "t-1"\n'
        'description = "Linear"\ncal_down_hz = 5\nretune_threshold_hz = 50\n',
    )
    service, uuids = await tracking_iss(tmp_path, client, toml)
    try:
        await service.start_track(25544, None, transponder=uuids[0])
        await service.set_calibration(-20, 30)
        [iss] = [s for s in load_settings(service.settings_path).satellites if s.norad_id == 25544]
        assert iss.transponders == [
            TransponderOverride(
                uuid=uuids[0],
                description="Linear",
                cal_down_hz=-20,
                cal_up_hz=30,
                retune_threshold_hz=50,
            )
        ]
    finally:
        await service.stop()


async def test_set_calibration_adds_a_satellite_entry_when_missing(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    service = await started_at(tmp_path, client, NOW, TWO_DEVICES)
    try:
        await service.store.upsert_transponders(
            [make_transponder("fo-1", norad_id=FO_29)], source="catalog-a"
        )
        await service.start_track(FO_29, None)
        await service.set_calibration(100, 200)
        [fo] = [s for s in load_settings(service.settings_path).satellites if s.norad_id == FO_29]
        assert fo.transponders == [TransponderOverride(uuid="fo-1", cal_down_hz=100, cal_up_hz=200)]
    finally:
        await service.stop()


async def test_set_calibration_without_a_track_leaves_the_settings_alone(
    two_devices: Service,
) -> None:
    before = two_devices.settings_path.read_bytes()
    with pytest.raises(TrackIdle, match="no track is running"):
        await two_devices.set_calibration(100, 200)
    assert two_devices.settings_path.read_bytes() == before


async def test_set_calibration_on_a_track_without_a_transponder_is_refused(
    two_devices: Service,
) -> None:
    service = two_devices
    await load_elements(service)
    await service.start_track(25544, None)
    before = service.settings_path.read_bytes()
    with pytest.raises(TrackIdle, match="no transponder"):
        await service.set_calibration(100, 200)
    assert service.settings_path.read_bytes() == before


class MovingClock:
    """A clock that stays put until a test moves it."""

    def __init__(self, when: datetime = NOW) -> None:
        self._when = when

    def now(self) -> datetime:
        return self._when

    def set(self, when: datetime) -> None:
        self._when = when


SCHEDULED = TWO_DEVICES + "\n[scheduler]\nauto = true\n"


def scheduled_service(
    tmp_path: Path, client: httpx.AsyncClient, clock: MovingClock, settings: str = SCHEDULED
) -> Service:
    (tmp_path / "stams.toml").write_text(settings)
    return Service(
        tmp_path,
        http_client=client,
        now=clock.now,
        tracker_sleep=ParkTickSleep(),
        scheduler_sleep=ParkTickSleep(),
    )


@pytest.fixture
def clock() -> MovingClock:
    return MovingClock()


@pytest.fixture
async def scheduled(
    tmp_path: Path, client: httpx.AsyncClient, clock: MovingClock
) -> AsyncIterator[Service]:
    service = scheduled_service(tmp_path, client, clock)
    await service.start()
    try:
        await load_trackable(service)
        yield service
    finally:
        await service.stop()


async def load_trackable(service: Service) -> None:
    """Load elements, and a transponder for each scheduled satellite so its passes track."""
    await load_elements(service)
    transponders = [make_transponder(f"t-{n}", norad_id=n) for n in (25544, 7530)]
    await service.store.upsert_transponders(transponders, source="catalog-a")


def near(a: datetime | None, b: datetime) -> bool:
    """Whether two predictions of one AOS agree within the scheduler's one-second match."""
    return a is not None and abs(a - b) <= timedelta(seconds=1)


def rows_of(service: Service, status: ScheduleStatus) -> list[ScheduledPass]:
    return [r for r in service.schedule() if r.status is status]


async def scheduler_track(service: Service, clock: MovingClock) -> ScheduledPass:
    await service.scheduler.tick()
    first = rows_of(service, ScheduleStatus.QUEUED)[0]
    clock.set(first.aos - timedelta(seconds=120))
    await service.scheduler.tick()
    return first


async def test_service_starts_and_stops_the_scheduler(
    tmp_path: Path, client: httpx.AsyncClient, clock: MovingClock
) -> None:
    service = scheduled_service(tmp_path, client, clock)
    with pytest.raises(RuntimeError):
        _ = service.scheduler
    await service.start()
    try:
        assert isinstance(service.scheduler, Scheduler)
    finally:
        await service.stop()
    with pytest.raises(RuntimeError):
        _ = service.scheduler
    with pytest.raises(RuntimeError):
        service.schedule()


async def test_schedule_lists_passes_with_statuses(scheduled: Service) -> None:
    await scheduled.scheduler.tick()
    rows = scheduled.schedule()
    assert rows
    assert {r.status for r in rows} <= {ScheduleStatus.QUEUED, ScheduleStatus.CANDIDATE}
    assert rows == sorted(rows, key=lambda r: r.aos)
    assert {r.norad_id for r in rows} == {25544, 7530}


async def test_scheduler_starts_a_pass_at_lead_time(scheduled: Service, clock: MovingClock) -> None:
    first = await scheduler_track(scheduled, clock)
    status = scheduled.track_status()
    assert status.norad_id == first.norad_id
    assert near(status.aos, first.aos)
    assert status.origin is TrackOrigin.SCHEDULER
    assert status.state is TrackState.ARMED


async def test_force_pass_round_trips(scheduled: Service) -> None:
    await scheduled.scheduler.tick()
    row = rows_of(scheduled, ScheduleStatus.QUEUED)[0]

    forced = await scheduled.force_pass(row.norad_id, row.aos, forced=True)
    assert forced.status is ScheduleStatus.FORCED
    assert [r.aos for r in rows_of(scheduled, ScheduleStatus.FORCED)] == [row.aos]

    unforced = await scheduled.force_pass(row.norad_id, row.aos, forced=False)
    assert unforced.status is ScheduleStatus.QUEUED
    assert rows_of(scheduled, ScheduleStatus.FORCED) == []


async def test_force_unknown_pass_raises(scheduled: Service) -> None:
    await scheduled.scheduler.tick()
    with pytest.raises(ScheduleRejected):
        await scheduled.force_pass(99999, NOW + timedelta(hours=1), forced=True)


def with_satellite(service: Service, norad_id: int, **changes: Any) -> dict[str, Any]:
    satellites = [s.model_dump(mode="json") for s in service.settings.satellites]
    next(s for s in satellites if s["norad_id"] == norad_id).update(changes)
    return {"satellites": satellites}


async def test_settings_change_invalidates_the_schedule(scheduled: Service) -> None:
    await scheduled.scheduler.tick()
    patch = with_satellite(scheduled, 25544, min_elevation_deg=90.0)
    patch["satellites"][1]["enabled"] = False

    await scheduled.update_settings(patch)
    await scheduled.scheduler.tick()

    rows = scheduled.schedule()
    assert rows
    assert {r.norad_id for r in rows} == {25544}
    assert {(r.status, r.reason) for r in rows} == {(ScheduleStatus.CANDIDATE, "below 90° minimum")}
    updates = [e for e in scheduled.events.recent() if e["type"] == "schedule.updated"]
    assert updates[-1]["data"]["reason"] == "settings"


@pytest.mark.parametrize(
    "patch",
    [
        {"scheduler": {"horizon_hours": 6}},
        {"location": {"latitude": -33.9, "longitude": 18.4}},
    ],
    ids=["scheduler", "location"],
)
async def test_scheduler_and_location_changes_invalidate_the_schedule(
    scheduled: Service, patch: dict[str, Any]
) -> None:
    await scheduled.scheduler.tick()
    before = [(r.norad_id, r.aos) for r in scheduled.schedule()]

    await scheduled.update_settings(patch)
    await scheduled.scheduler.tick()

    assert [(r.norad_id, r.aos) for r in scheduled.schedule()] != before
    updates = [e for e in scheduled.events.recent() if e["type"] == "schedule.updated"]
    assert updates[-1]["data"]["reason"] == "settings"


CELESTRAK = SCHEDULED.replace(
    'name = "celestrak"\nenabled = false',
    'name = "celestrak"\nenabled = true\n\n[sources.settings]\ngroups = ["amateur"]',
)


async def test_catalog_update_invalidates_the_schedule(tmp_path: Path, clock: MovingClock) -> None:
    online = asyncio.Event()

    def celestrak(request: httpx.Request) -> httpx.Response:
        if not online.is_set():
            raise httpx.ConnectError("offline", request=request)
        return httpx.Response(200, text=CSV.read_text())

    async with httpx.AsyncClient(transport=httpx.MockTransport(celestrak)) as http:
        service = scheduled_service(tmp_path, http, clock, CELESTRAK)
        await service.start()
        try:
            transponders = [make_transponder(f"t-{n}", norad_id=n) for n in (25544, 7530)]
            await service.store.upsert_transponders(transponders, source="catalog-a")
            await service.scheduler.tick()
            assert service.schedule() == []
            online.set()

            await service.refresh.refresh_now("celestrak")
            await service.scheduler.tick()

            assert {r.norad_id for r in service.schedule()} == {25544, 7530}
            updates = [e for e in service.events.recent() if e["type"] == "schedule.updated"]
            assert updates[-1]["data"]["reason"] == "catalog"
        finally:
            await service.stop()


async def test_disabling_a_running_satellite_does_not_stop_its_track(
    scheduled: Service, clock: MovingClock
) -> None:
    first = await scheduler_track(scheduled, clock)

    await scheduled.update_settings(with_satellite(scheduled, 25544, enabled=False))
    await scheduled.scheduler.tick()

    status = scheduled.track_status()
    assert near(status.aos, first.aos)
    assert (status.state, status.reason) == (TrackState.ARMED, None)
    assert all(r.norad_id != 25544 for r in scheduled.schedule())


async def test_restart_queues_only_future_passes(
    tmp_path: Path, client: httpx.AsyncClient, clock: MovingClock
) -> None:
    service = scheduled_service(tmp_path, client, clock)
    await service.start()
    try:
        await load_trackable(service)
        await service.scheduler.tick()
        first, *later = rows_of(service, ScheduleStatus.QUEUED)
        kept = next(r for r in later if r.aos > first.los + timedelta(hours=1))
        await service.force_pass(kept.norad_id, kept.aos, forced=True)
    finally:
        await service.stop()
    db = await open_db(tmp_path / "stams.db")
    try:
        left_open = await PassHistory(db).start(first, {"rotator": "r"}, transponder_uuid=None)
    finally:
        await db.close()

    clock.set(first.los + timedelta(seconds=1))
    service = scheduled_service(tmp_path, client, clock, (tmp_path / "stams.toml").read_text())
    await service.start()
    try:
        await service.scheduler.tick()
        rows = service.schedule()
        assert rows
        assert all(r.los > clock.now() for r in rows)
        assert not any(r.norad_id == first.norad_id and near(r.aos, first.aos) for r in rows)
        assert service.track_status().state is TrackState.IDLE
        [record] = [r for r in await service.history.recent() if near(r.aos, first.aos)]
        assert (record.id, record.outcome, record.outcome_reason) == (
            left_open,
            "aborted",
            "service restarted",
        )
        [row] = [r for r in rows if r.norad_id == kept.norad_id and near(r.aos, kept.aos)]
        assert row.status is not ScheduleStatus.FORCED
    finally:
        await service.stop()


async def test_manual_start_over_scheduler_track_needs_preempt(
    scheduled: Service, clock: MovingClock
) -> None:
    first = await scheduler_track(scheduled, clock)
    second = next(p for p in await iss_passes(scheduled) if p.aos > first.los)

    with pytest.raises(TrackBusy):
        await scheduled.start_track(second.norad_id, second.aos)
    status = await scheduled.start_track(second.norad_id, second.aos, preempt=True)

    assert (status.aos, status.origin) == (second.aos, TrackOrigin.MANUAL)
    records = await scheduled.history.recent()
    assert near(records[-1].aos, first.aos)
    assert records[-1].outcome_reason == "preempted by operator"


async def park_scheduler_track(service: Service, clock: MovingClock) -> ScheduledPass:
    """Start a scheduler track and tick it past LOS, where its rotator starts parking."""
    first = await scheduler_track(service, clock)
    clock.set(first.aos + timedelta(seconds=30))
    await service.tracker.tick()
    assert service.track_status().state is TrackState.TRACKING
    clock.set(first.los + timedelta(seconds=1))
    await service.tracker.tick()
    assert service.track_status().state is TrackState.PARKING
    return first


async def test_operator_preempt_while_parking_completes_the_pass(
    scheduled: Service, clock: MovingClock
) -> None:
    first = await park_scheduler_track(scheduled, clock)
    second = next(p for p in await iss_passes(scheduled) if p.aos > first.los)

    await scheduled.start_track(second.norad_id, second.aos, preempt=True)

    record = next(r for r in await scheduled.history.recent() if near(r.aos, first.aos))
    assert (record.outcome, record.outcome_reason) == (
        "completed",
        "park cut short: preempted by operator",
    )


async def test_forced_pass_preempting_a_parking_track_completes_it(
    scheduled: Service, clock: MovingClock
) -> None:
    first = await park_scheduler_track(scheduled, clock)
    second = next(r for r in scheduled.schedule() if r.aos - timedelta(seconds=120) > first.los)
    await scheduled.force_pass(second.norad_id, second.aos, forced=True)
    clock.set(second.aos - timedelta(seconds=120))

    await scheduled.scheduler.tick()

    status = scheduled.track_status()
    assert (status.norad_id, status.origin) == (second.norad_id, TrackOrigin.SCHEDULER)
    assert near(status.aos, second.aos)
    record = next(r for r in await scheduled.history.recent() if near(r.aos, first.aos))
    assert (record.outcome, record.outcome_reason) == (
        "completed",
        f"park cut short: preempted by {second.name}",
    )


DECODERS = (
    LOCATED
    + """
[[decoders]]
name = "d1"
driver = "sim"

[decoders.settings]
interval_s = 3600.0

[[decoders]]
name = "d2"
driver = "sim"

[decoders.settings]
interval_s = 3600.0

[[decoders]]
name = "off"
driver = "sim"
enabled = false

[[sources]]
name = "celestrak"
enabled = false
"""
)


def decoder_events(events: list[dict[str, Any]]) -> set[str]:
    return {e["data"]["name"] for e in events if e["type"] == "decoder.health"}


@pytest.fixture
async def with_decoders(tmp_path: Path, client: httpx.AsyncClient) -> AsyncIterator[Service]:
    (tmp_path / "stams.toml").write_text(DECODERS)
    service = make_service(tmp_path, client)
    await service.start()
    try:
        yield service
    finally:
        await service.stop()


async def test_start_builds_decoders_and_publishes_their_health(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    (tmp_path / "stams.toml").write_text(DECODERS)
    service = make_service(tmp_path, client)
    queue = service.events.subscribe()
    await service.start()
    try:
        await asyncio.sleep(0)
        assert decoder_events(drain(queue)) == {"d1", "d2"}
        by_name = {d.config.name: d.health for d in service.decoders()}
        assert by_name["d1"].state.value == "connected"
        assert (by_name["off"].state.value, by_name["off"].message) == ("disconnected", "disabled")
    finally:
        await service.stop()


async def test_changing_a_decoder_restarts_only_that_decoder(with_decoders: Service) -> None:
    service = with_decoders
    kept = service.telemetry.supervisor("d1")
    queue = service.events.subscribe()
    decoders = [d.model_dump(mode="json") for d in service.settings.decoders]
    decoders[1]["settings"] = {"interval_s": 7200.0}
    await service.update_settings({"decoders": decoders})
    await asyncio.sleep(0)
    assert decoder_events(drain(queue)) == {"d2"}
    assert service.telemetry.supervisor("d1") is kept


async def test_invalid_decoder_settings_are_refused_before_saving(with_decoders: Service) -> None:
    service = with_decoders
    before = service.settings_path.read_bytes()
    bad = {"name": "k", "driver": "kiss_tcp", "settings": {"host": "127.0.0.1", "port": "x"}}
    with pytest.raises(ConfigError) as err:
        await service.update_settings({"decoders": [bad]})
    assert err.value.errors[0].field == "decoders[0].settings.port"
    assert service.settings_path.read_bytes() == before


async def test_retest_decoder_reconnects(with_decoders: Service) -> None:
    service = with_decoders
    decoder = await service.retest_decoder("d1")
    assert decoder.config.name == "d1"
    assert decoder.health.state.value == "connected"
    off = (await service.retest_decoder("off")).health
    assert (off.state.value, off.message) == ("disconnected", "disabled")
    with pytest.raises(KeyError):
        await service.retest_decoder("nope")


async def test_retest_decoder_reports_a_failed_connect(with_decoders: Service) -> None:
    service = with_decoders
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    refused = {"name": "kiss", "driver": "kiss_tcp", "settings": {"port": port}}
    await service.update_settings({"decoders": [refused]})
    health = (await service.retest_decoder("kiss")).health
    assert health.state.value == "faulted"
    assert health.message


async def test_decoders_start_after_the_scheduler(
    tmp_path: Path, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    real_scheduler, real_telemetry = Service._start_scheduler, Service._start_telemetry

    def scheduler(self: Service) -> None:
        order.append("scheduler")
        real_scheduler(self)

    async def telemetry(self: Service, decoders: list[DecoderSupervisor]) -> None:
        order.append("telemetry")
        await real_telemetry(self, decoders)

    monkeypatch.setattr(Service, "_start_scheduler", scheduler)
    monkeypatch.setattr(Service, "_start_telemetry", telemetry)
    service = make_service(tmp_path, client)
    await service.start()
    await service.stop()
    assert order == ["scheduler", "telemetry"]


async def test_an_invalid_decoder_table_fails_start_before_devices_connect(
    tmp_path: Path, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[str] = []
    monkeypatch.setattr(Service, "_build_station", lambda self: built.append("station"))
    bad = '\n[[decoders]]\nname = "k"\ndriver = "kiss_tcp"\n[decoders.settings]\nport = "x"\n'
    (tmp_path / "stams.toml").write_text(LOCATED + bad)
    service = make_service(tmp_path, client)
    with pytest.raises(ConfigError) as err:
        await service.start()
    assert err.value.errors[0].field == "decoders[0].settings.port"
    assert built == []
    assert not service.started


async def test_a_telemetry_stop_failure_still_stops_the_tracker_and_scheduler(
    with_decoders: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = with_decoders
    tracker, scheduler = service.tracker, service.scheduler
    stopped: list[str] = []
    real_tracker, real_scheduler = tracker.stop, scheduler.stop

    async def fail() -> None:
        raise RuntimeError("decoders stuck")

    async def tracker_stop(reason: str = "") -> None:
        stopped.append("tracker")
        await real_tracker(reason)

    async def scheduler_stop() -> None:
        stopped.append("scheduler")
        await real_scheduler()

    monkeypatch.setattr(service.telemetry, "stop", fail)
    monkeypatch.setattr(tracker, "stop", tracker_stop)
    monkeypatch.setattr(scheduler, "stop", scheduler_stop)
    with pytest.raises(RuntimeError, match="decoders stuck"):
        await service.stop()
    assert stopped == ["scheduler", "tracker"]


async def test_a_tracker_stop_failure_still_stops_decoders(
    with_decoders: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = with_decoders
    decoders = list(service.telemetry.decoders)

    async def fail(reason: str = "") -> None:
        raise RuntimeError("tracker stuck")

    monkeypatch.setattr(service.tracker, "stop", fail)
    with pytest.raises(RuntimeError, match="tracker stuck"):
        await service.stop()
    assert all(d.health.state.value == "disconnected" for d in decoders)


async def test_stop_stops_decoders(tmp_path: Path, client: httpx.AsyncClient) -> None:
    (tmp_path / "stams.toml").write_text(DECODERS)
    service = make_service(tmp_path, client)
    await service.start()
    decoders = list(service.telemetry.decoders)
    await service.stop()
    assert all(d.health.state.value == "disconnected" for d in decoders)
    with pytest.raises(RuntimeError):
        _ = service.telemetry


async def test_decoder_reconnects_mid_pass_and_frames_keep_filing(
    tmp_path: Path, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("stams.telemetry.supervisor.DEFAULT_BACKOFF_S", (0.01,))
    server = FakeKissServer()
    await server.start()
    kiss = {
        "name": "kiss",
        "driver": "kiss_tcp",
        "settings": {"host": "127.0.0.1", "port": server.port},
    }
    service = None
    try:
        service, _ = await tracking_iss(tmp_path, client)
        await service.start_track(25544, None)
        before = service.track_status()
        await service.update_settings({"decoders": [kiss]})
        await server.wait_for_clients(1)
        await server.send_frame(b"one")
        await wait_frames(service, 1)
        await server.disconnect_clients()
        await wait_decoder(service, "faulted")
        await wait_decoder(service, "connected")
        await server.wait_for_clients(2)
        await server.send_frame(b"two")
        await wait_frames(service, 2)
        records = await service.telemetry_frames(10)
        assert {r.pass_id for r in records} == {before.pass_id}
        assert before.pass_id is not None
        assert {r.norad_id for r in records} == {25544}
        assert service.track_status().state is before.state
    finally:
        if service is not None:
            await service.stop()
        await server.stop()


async def test_a_dropped_frame_shows_in_the_decoder_status(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    server = FakeKissServer()
    await server.start()
    kiss = {
        "name": "kiss",
        "driver": "kiss_tcp",
        "settings": {"host": "127.0.0.1", "port": server.port},
    }
    (tmp_path / "stams.toml").write_text(DECODERS)
    service = make_service(tmp_path, client)
    await service.start()
    try:
        await service.update_settings({"decoders": [kiss]})
        await server.wait_for_clients(1)
        await server.send(b"\xc0\x00A\xdbZ\xc0")
        await server.send_frame(b"ok")
        await wait_frames(service, 1)
        (decoder,) = service.decoders()
        assert decoder.health.last_value == "1 frames, 1 dropped"
    finally:
        await service.stop()
        await server.stop()


async def wait_frames(service: Service, count: int) -> None:
    async with asyncio.timeout(2):
        while len(await service.telemetry_frames(10)) < count:
            await asyncio.sleep(0.005)


async def wait_decoder(service: Service, state: str) -> None:
    async with asyncio.timeout(2):
        while service.telemetry.supervisor("kiss").health.state.value != state:
            await asyncio.sleep(0)
