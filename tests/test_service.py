"""Tests for service lifecycle, settings updates, and pass listing."""

import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from importlib.metadata import EntryPoint
from pathlib import Path

import httpx
import pytest

from stams import __version__
from stams.catalog.omm import parse_omm_csv
from stams.config import PttPolicy, default_settings, load_settings
from stams.errors import ConfigError
from stams.service import Service
from stams.sources import registry
from stams.sources.registry import ELEMENT_SOURCES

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


def not_found(request: httpx.Request) -> httpx.Response:
    return httpx.Response(404)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.MockTransport(not_found)) as http:
        yield http


def make_service(data_dir: Path, client: httpx.AsyncClient) -> Service:
    return Service(data_dir, http_client=client, now=lambda: NOW)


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
        assert "location" in caplog.text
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
    monkeypatch.setattr(registry, "entry_points", lambda *, group: [broken])
    (tmp_path / "stams.toml").write_text(LOCATED + '\n[[sources]]\nname = "shaky"\n')
    with pytest.raises(ConfigError) as excinfo:
        await make_service(tmp_path, client).start()
    assert excinfo.value.field == "sources[0].name"
    assert "'shaky'" in str(excinfo.value)
    assert "failed to load" in str(excinfo.value)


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
    service = Service(tmp_path)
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
        await service.store.upsert_elements(elements)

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
        assert updated.location.latitude == 41.0
        assert updated.location.name == "Boulder"
        assert service.settings is updated
        assert load_settings(tmp_path / "stams.toml") == updated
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


async def test_update_settings_rebuilds_station_when_devices_change(
    tmp_path: Path, client: httpx.AsyncClient
) -> None:
    (tmp_path / "stams.toml").write_text(LOCATED)
    service = make_service(tmp_path, client)
    await service.start()
    try:
        queue = service.events.subscribe()
        before = service.station
        await service.update_settings(
            {"devices": [{"name": "r1", "driver": "sim", "roles": ["uplink", "downlink"]}]}
        )
        assert service.station is not before
        assert [d.name for d in service.station.devices] == ["r1"]
        events = [queue.get_nowait() for _ in range(queue.qsize())]
        changed = [e["data"] for e in events if e["type"] == "settings.changed"]
        assert changed == [{"changed": ["devices"]}]
    finally:
        await service.stop()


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
