"""Tests for the ``stams`` command line interface."""

import asyncio
import json
import logging
import tomllib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
import uvicorn
from typer.testing import CliRunner

from stams.catalog.models import ElementSet
from stams.catalog.store import CatalogStore
from stams.cli.main import app
from stams.cli.server import configure_logging
from stams.db import open_db
from stams.service import Service

BASE = "http://127.0.0.1:8730/api/v1"
runner = CliRunner()


def make_pass(name: str = "ISS", stale: bool = False) -> dict[str, Any]:
    aos = datetime(2026, 12, 3, 18, 0, tzinfo=UTC)
    return {
        "norad_id": 25544,
        "name": name,
        "aos": aos.isoformat(),
        "aos_azimuth_deg": 10.0,
        "max_time": (aos + timedelta(minutes=5)).isoformat(),
        "max_elevation_deg": 62.4,
        "max_azimuth_deg": 90.0,
        "los": (aos + timedelta(minutes=10, seconds=5)).isoformat(),
        "los_azimuth_deg": 170.0,
        "duration_s": 605.0,
        "stale": stale,
        "trackable": True,
        "transponder_uuid": None,
    }


def test_passes_table_renders() -> None:
    with respx.mock:
        route = respx.get(f"{BASE}/passes").respond(json=[make_pass(), make_pass("AO-7", True)])
        result = runner.invoke(app, ["passes", "--hours", "12", "--min-el", "20"])
    assert result.exit_code == 0, result.output
    assert route.calls.last.request.url.params["hours"] == "12.0"
    assert route.calls.last.request.url.params["min_elevation"] == "20.0"
    assert "ISS" in result.stdout
    assert "10:05" in result.stdout
    assert "62.4" in result.stdout
    assert "AO-7*" in result.stdout
    assert "* elements older than 30 days" in result.stdout


def test_passes_json_passthrough() -> None:
    body = [make_pass()]
    with respx.mock:
        respx.get(f"{BASE}/passes").respond(json=body)
        result = runner.invoke(app, ["--json", "passes"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == body


def test_url_option_selects_server() -> None:
    with respx.mock:
        route = respx.get("http://10.0.0.5:9000/api/v1/satellites").respond(json=[])
        result = runner.invoke(app, ["--url", "http://10.0.0.5:9000", "sats", "list"])
    assert result.exit_code == 0, result.output
    assert route.called


def test_sats_enable_calls_patch() -> None:
    sat = {"norad_id": 7530, "name": "AO-7", "enabled": True}
    with respx.mock:
        route = respx.patch(f"{BASE}/satellites/7530").respond(json=sat)
        result = runner.invoke(app, ["sats", "enable", "7530"])
    assert result.exit_code == 0, result.output
    assert json.loads(route.calls.last.request.content) == {"enabled": True}


def test_sats_disable_sends_false() -> None:
    sat = {"norad_id": 7530, "name": "AO-7", "enabled": False}
    with respx.mock:
        route = respx.patch(f"{BASE}/satellites/7530").respond(json=sat)
        result = runner.invoke(app, ["sats", "disable", "7530"])
    assert result.exit_code == 0, result.output
    assert json.loads(route.calls.last.request.content) == {"enabled": False}


def test_sats_list_table() -> None:
    sat = {
        "norad_id": 7530,
        "name": "AO-7",
        "enabled": True,
        "trackable": False,
        "epoch": "2026-12-01T10:31:08+00:00",
    }
    with respx.mock:
        respx.get(f"{BASE}/satellites").respond(json=[sat])
        result = runner.invoke(app, ["sats", "list"])
    assert result.exit_code == 0, result.output
    assert "7530" in result.stdout
    assert "AO-7" in result.stdout


def test_error_detail_exit_code_1() -> None:
    with respx.mock:
        respx.patch(f"{BASE}/satellites/1").respond(404, json={"detail": "unknown satellite 1"})
        result = runner.invoke(app, ["sats", "enable", "1"])
    assert result.exit_code == 1
    assert "error: unknown satellite 1" in result.stderr


def test_error_field_detail_is_rendered() -> None:
    detail = [{"field": "devices[0].driver", "message": "unknown radio driver"}]
    with respx.mock:
        respx.post(f"{BASE}/devices/radio/test").respond(422, json={"detail": detail})
        result = runner.invoke(app, ["devices", "test", "radio"])
    assert result.exit_code == 1
    assert "error: devices[0].driver: unknown radio driver" in result.stderr


def test_unreachable_server_exits_1() -> None:
    with respx.mock:
        respx.get(f"{BASE}/passes").mock(side_effect=httpx.ConnectError("refused"))
        result = runner.invoke(app, ["passes"])
    assert result.exit_code == 1
    assert "error: cannot reach http://127.0.0.1:8730" in result.stderr


def test_sources_status_and_actions() -> None:
    status = {
        "name": "celestrak",
        "last_ok": None,
        "last_attempt": None,
        "last_error": "boom",
        "halted": True,
        "message": "",
    }
    with respx.mock:
        respx.get(f"{BASE}/sources").respond(json=[status])
        refresh = respx.post(f"{BASE}/sources/celestrak/refresh").respond(json=status)
        clear = respx.post(f"{BASE}/sources/celestrak/clear").respond(json=status)
        listed = runner.invoke(app, ["sources", "status"])
        refreshed = runner.invoke(app, ["sources", "refresh", "celestrak"])
        cleared = runner.invoke(app, ["sources", "clear", "celestrak"])
    assert "boom" in listed.stdout
    assert refreshed.exit_code == 0 and refresh.called
    assert cleared.exit_code == 0 and clear.called


def device(name: str, roles: list[str], last_value: str | None = None) -> dict[str, Any]:
    return {
        "config": {"name": name, "driver": "sim", "roles": roles},
        "health": {
            "state": "connected",
            "message": "",
            "since": "2026-12-03T00:00:00+00:00",
            "last_value": last_value,
        },
    }


def test_devices_list_and_test() -> None:
    health = device("rot", ["rotator"])["health"]
    with respx.mock:
        respx.get(f"{BASE}/devices").respond(json=[device("rot", ["rotator"])])
        respx.post(f"{BASE}/devices/rot/test").respond(json=health)
        listed = runner.invoke(app, ["devices", "list"])
        tested = runner.invoke(app, ["devices", "test", "rot"])
    assert "rot" in listed.stdout and "connected" in listed.stdout
    assert tested.exit_code == 0 and "connected" in tested.stdout


def test_rotor_pos_prints_position() -> None:
    with respx.mock:
        respx.get(f"{BASE}/devices/rot/position").respond(
            json={"azimuth_deg": 120.0, "elevation_deg": 45.25}
        )
        result = runner.invoke(app, ["rotor", "pos", "rot"])
    assert result.exit_code == 0, result.output
    assert "rot: az 120.0 el 45.2" in result.stdout


def test_rotor_pos_unknown_device_exits_1() -> None:
    with respx.mock:
        respx.get(f"{BASE}/devices/nope/position").respond(
            404, json={"detail": "unknown device 'nope'; configured: []"}
        )
        result = runner.invoke(app, ["rotor", "pos", "nope"])
    assert result.exit_code == 1
    assert "unknown device 'nope'" in result.stderr


def test_rotor_goto_and_park() -> None:
    with respx.mock:
        goto = respx.post(f"{BASE}/devices/rot/rotor").respond(204)
        park = respx.post(f"{BASE}/devices/rot/park").respond(204)
        went = runner.invoke(app, ["rotor", "goto", "rot", "180", "45.5"])
        parked = runner.invoke(app, ["rotor", "park", "rot"])
    assert went.exit_code == 0, went.output
    assert json.loads(goto.calls.last.request.content) == {
        "azimuth_deg": 180.0,
        "elevation_deg": 45.5,
    }
    assert parked.exit_code == 0 and park.called


def test_radio_freq_and_mode() -> None:
    with respx.mock:
        freq = respx.post(f"{BASE}/devices/vhf/frequency").respond(204)
        mode = respx.post(f"{BASE}/devices/vhf/mode").respond(204)
        tuned = runner.invoke(app, ["radio", "freq", "vhf", "main", "145800000"])
        moded = runner.invoke(app, ["radio", "mode", "vhf", "main", "fm"])
    assert tuned.exit_code == 0, tuned.output
    assert moded.exit_code == 0, moded.output
    assert json.loads(freq.calls.last.request.content) == {"vfo": "main", "hz": 145800000}
    assert json.loads(mode.calls.last.request.content) == {"vfo": "main", "mode": "fm"}


def test_help_lists_every_command() -> None:
    result = runner.invoke(app, ["--help"])
    for name in ("serve", "demo", "passes", "sats", "sources", "devices", "rotor", "radio"):
        assert name in result.stdout


class _FakeUvicorn:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, application: object, **kwargs: Any) -> None:
        self.calls.append({"app": application, **kwargs})


@pytest.fixture
def fake_uvicorn(monkeypatch: pytest.MonkeyPatch) -> _FakeUvicorn:
    fake = _FakeUvicorn()
    monkeypatch.setattr(uvicorn, "run", fake)
    return fake


@pytest.fixture(autouse=True)
def stams_logger() -> Iterator[logging.Logger]:
    logger = logging.getLogger("stams")
    handlers, level = list(logger.handlers), logger.level
    try:
        yield logger
    finally:
        logger.handlers[:] = handlers
        logger.setLevel(level)


class _LifespanUvicorn(_FakeUvicorn):
    """Starts and stops the application as uvicorn would, without opening a socket."""

    def __call__(self, application: Any, **kwargs: Any) -> None:
        super().__call__(application, **kwargs)

        async def cycle() -> None:
            async with application.router.lifespan_context(application):
                pass

        asyncio.run(cycle())


def test_serve_logs_unset_location_through_a_stams_handler(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    stams_logger: logging.Logger,
) -> None:
    monkeypatch.setattr(uvicorn, "run", _LifespanUvicorn())
    (tmp_path / "stams.toml").write_text('[[sources]]\nname = "celestrak"\nenabled = false\n')
    with caplog.at_level(logging.WARNING, logger="stams.service"):
        result = runner.invoke(app, ["serve", "--data-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("location is not set" in m for m in warnings)
    handlers = [h for h in stams_logger.handlers if h.name == "stams-cli"]
    assert len(handlers) == 1
    assert stams_logger.level == logging.INFO


def test_configure_logging_installs_one_handler(stams_logger: logging.Logger) -> None:
    configure_logging()
    configure_logging()
    assert [h.name for h in stams_logger.handlers].count("stams-cli") == 1


def test_serve_warns_on_non_loopback_bind(tmp_path: Path, fake_uvicorn: _FakeUvicorn) -> None:
    result = runner.invoke(app, ["serve", "--bind", "0.0.0.0:8730", "--data-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert (
        "Warning: STAMS has no authentication; binding to 0.0.0.0 exposes "
        "control of your station to the network." in result.stderr
    )
    assert fake_uvicorn.calls[0]["host"] == "0.0.0.0"
    assert fake_uvicorn.calls[0]["port"] == 8730


def test_serve_loopback_has_no_warning_and_uses_saved_bind(
    tmp_path: Path, fake_uvicorn: _FakeUvicorn
) -> None:
    (tmp_path / "stams.toml").write_text(
        '[location]\nname = "x"\nlatitude = 1\nlongitude = 2\nelevation_m = 3\n'
        '[server]\nbind = "127.0.0.1:9999"\n'
    )
    result = runner.invoke(app, ["serve", "--data-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "Warning" not in result.stderr
    assert fake_uvicorn.calls[0]["host"] == "127.0.0.1"
    assert fake_uvicorn.calls[0]["port"] == 9999


LOCATION_TOML = '[location]\nname = "x"\nlatitude = 1\nlongitude = 2\nelevation_m = 3\n'


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        (
            '[[devices]]\nname = "r"\ndriver = "nope"\n',
            "error: devices[0].driver: unknown radio driver 'nope'",
        ),
        (
            '[roles.preference]\nuplink = ["gone"]\n',
            "error: roles.preference.uplink[0]: unknown device 'gone'",
        ),
        ('[[sources]]\nname = "nope"\n', "error: sources[0].name: unknown source 'nope'"),
    ],
    ids=["driver", "reference", "source"],
)
def test_serve_reports_config_errors_without_traceback(
    tmp_path: Path, fake_uvicorn: _FakeUvicorn, extra: str, expected: str
) -> None:
    (tmp_path / "stams.toml").write_text(LOCATION_TOML + extra)
    result = runner.invoke(app, ["serve", "--bind", "127.0.0.1:8730", "--data-dir", str(tmp_path)])
    assert result.exit_code == 1
    assert result.stderr.startswith(expected)
    assert "Traceback" not in result.output
    assert not fake_uvicorn.calls


def test_serve_rejects_malformed_bind(tmp_path: Path, fake_uvicorn: _FakeUvicorn) -> None:
    result = runner.invoke(app, ["serve", "--bind", "nonsense", "--data-dir", str(tmp_path)])
    assert result.exit_code != 0
    assert not fake_uvicorn.calls


def test_demo_writes_config_and_seeds_elements(tmp_path: Path, fake_uvicorn: _FakeUvicorn) -> None:
    result = runner.invoke(app, ["demo", "--data-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    config = tomllib.loads((tmp_path / "stams.toml").read_text())
    assert [d["name"] for d in config["devices"]] == ["hf", "vhf", "rotor"]
    assert all(not s["enabled"] for s in config["sources"])
    assert fake_uvicorn.calls[0]["host"] == "127.0.0.1"

    async def stored() -> dict[int, ElementSet]:
        db = await open_db(tmp_path / "stams.db")
        try:
            return await CatalogStore(db).all_latest_elements()
        finally:
            await db.close()

    elements = asyncio.run(stored())
    assert 25544 in elements
    assert {s["norad_id"] for s in config["satellites"]} == set(elements)


def refuse(request: httpx.Request) -> httpx.Response:
    return httpx.Response(404)


async def demo_selection(data_dir: Path) -> tuple[int, dict[int, str | None]]:
    db = await open_db(data_dir / "stams.db")
    try:
        stored = await CatalogStore(db).transponders_for(100465)
    finally:
        await db.close()
    async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as http:
        service = Service(data_dir, http_client=http)
        await service.start()
        try:
            picks: dict[int, str | None] = {}
            for norad_id in (100465, 7530):
                satellite = await service.catalog.satellite(norad_id)
                assert satellite is not None
                for transponder in satellite.transponders:
                    selection = service.station.selection_for(satellite, transponder)
                    picks[transponder.downlink_center_hz or 0] = selection.downlink_primary
        finally:
            await service.stop()
    return len(stored), picks


def test_demo_seeds_transponders_and_selection_works(
    tmp_path: Path, fake_uvicorn: _FakeUvicorn
) -> None:
    result = runner.invoke(app, ["demo", "--data-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    stored, picks = asyncio.run(demo_selection(tmp_path))
    assert stored > 0
    assert picks[145_825_000] == "vhf"
    assert picks[29_450_000] == "hf"


def test_demo_refuses_to_overwrite_existing_config(
    tmp_path: Path, fake_uvicorn: _FakeUvicorn
) -> None:
    config = tmp_path / "stams.toml"
    config.write_bytes(b"# mine\n")
    result = runner.invoke(app, ["demo", "--data-dir", str(tmp_path)])
    assert result.exit_code == 1
    assert f"error: {config} exists; demo will not overwrite it" in result.stderr
    assert config.read_bytes() == b"# mine\n"
    assert not fake_uvicorn.calls


def test_passes_empty_prints_friendly_line() -> None:
    with respx.mock:
        respx.get(f"{BASE}/passes").respond(json=[])
        result = runner.invoke(app, ["passes", "--hours", "6", "--min-el", "30"])
    assert result.exit_code == 0, result.output
    assert "No passes in the next 6 hours above 30 degrees." in result.stdout
    assert "Satellite" not in result.stdout


def test_error_detail_list_body_renders() -> None:
    detail = [
        {"field": "body.hz", "message": "Input should be a valid integer"},
        {"field": "body.vfo", "message": "Input should be 'main'"},
    ]
    with respx.mock:
        respx.post(f"{BASE}/devices/vhf/frequency").respond(422, json={"detail": detail})
        result = runner.invoke(app, ["radio", "freq", "vhf", "main", "1"])
    assert result.exit_code == 1
    assert "error: body.hz: Input should be a valid integer\nbody.vfo: Input" in result.stderr


def test_non_json_success_body_exits_1() -> None:
    with respx.mock:
        respx.get(f"{BASE}/passes").respond(200, text="<html>")
        result = runner.invoke(app, ["passes"])
    assert result.exit_code == 1
    assert "error: response was not JSON" in result.stderr


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.2", "localhost", "[::1]"])
def test_loopback_hosts_do_not_warn(tmp_path: Path, fake_uvicorn: _FakeUvicorn, host: str) -> None:
    result = runner.invoke(app, ["serve", "--bind", f"{host}:8730", "--data-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "Warning" not in result.stderr


@pytest.mark.parametrize("bind", ["::1", "127.0.0.1:0", "127.0.0.1:70000"])
def test_serve_rejects_bad_bind(tmp_path: Path, fake_uvicorn: _FakeUvicorn, bind: str) -> None:
    result = runner.invoke(app, ["serve", "--bind", bind, "--data-dir", str(tmp_path)])
    assert result.exit_code != 0
    assert not fake_uvicorn.calls


def test_error_list_that_is_not_field_errors_falls_back_to_json() -> None:
    detail = [{"loc": ["body"], "msg": "x"}]
    with respx.mock:
        respx.post(f"{BASE}/devices/radio/test").respond(422, json={"detail": detail})
        result = runner.invoke(app, ["devices", "test", "radio"])
    assert result.exit_code == 1
    assert f"error: {json.dumps(detail)}" in result.stderr


def test_passes_without_location_prints_the_field_error() -> None:
    detail = [{"field": "location", "message": "location is not set"}]
    with respx.mock:
        respx.get(f"{BASE}/passes").respond(409, json={"detail": detail})
        result = runner.invoke(app, ["passes"])
    assert result.exit_code == 1
    assert result.stderr == "error: location: location is not set\n"
