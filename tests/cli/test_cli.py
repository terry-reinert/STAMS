"""Tests for the ``stams`` command line interface."""

import asyncio
import csv
import io
import json
import logging
import re
import time
import tomllib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from importlib import resources
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
import uvicorn
from typer.testing import CliRunner

from stams.catalog.models import ElementSet, Transponder
from stams.catalog.store import CatalogStore
from stams.cli.main import app
from stams.cli.server import configure_logging
from stams.db import open_db
from tests.service_factory import parked_service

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


def make_status(
    state: str = "armed",
    rotator: str | None = "rot",
    reason: str | None = None,
    radio_hz: tuple[int | None, int | None] = (None, None),
) -> dict[str, Any]:
    p = make_pass()
    idle = state == "idle"
    return {
        "state": state,
        "norad_id": None if idle else 25544,
        "name": None if idle else "ISS",
        "aos": None if idle else p["aos"],
        "los": None if idle else p["los"],
        "max_elevation_deg": None if idle else 62.4,
        "rotator": None if idle else rotator,
        "path_mode": None,
        "crosses_stop": False,
        "commanded": None,
        "readback": None,
        "look": None,
        "command_count": 0,
        "reason": reason,
        "pass_id": None if idle else 1,
        "transponder_uuid": None,
        "uplink": None,
        "downlink": None,
        "followers": [],
        "f_down_sat": None,
        "f_up_sat": None,
        "f_down_radio": radio_hz[0],
        "f_up_radio": radio_hz[1],
        "retune_count": 0,
        "tuning": "full",
        "origin": "manual",
    }


def local(iso: str) -> str:
    return datetime.fromisoformat(iso).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def state_line(status: dict[str, Any], rotator: str = "rot") -> str:
    aos, los = local(status["aos"]), local(status["los"])
    state = f"{status['state']} ({status['origin']})"
    return f"Tracking ISS: {state}, AOS {aos}, LOS {los}, rotator {rotator}"


def test_track_posts_the_satellite_and_prints_the_state_line() -> None:
    status = make_status()
    with respx.mock:
        route = respx.post(f"{BASE}/track").respond(201, json=status)
        result = runner.invoke(app, ["track", "25544"])
    assert result.exit_code == 0, result.output
    assert json.loads(route.calls.last.request.content) == {"norad_id": 25544}
    assert result.stdout.strip() == state_line(status)


def test_track_sends_the_requested_aos_in_utc() -> None:
    with respx.mock:
        route = respx.post(f"{BASE}/track").respond(201, json=make_status())
        result = runner.invoke(app, ["track", "25544", "--aos", "2026-12-03T19:00:00+01:00"])
    assert result.exit_code == 0, result.output
    body = json.loads(route.calls.last.request.content)
    assert body == {"norad_id": 25544, "aos": "2026-12-03T18:00:00+00:00"}


def test_track_preempt_sends_the_flag() -> None:
    with respx.mock:
        route = respx.post(f"{BASE}/track").respond(201, json=make_status())
        result = runner.invoke(app, ["track", "25544", "--preempt"])
        plain = runner.invoke(app, ["track", "25544"])
    assert result.exit_code == 0, result.output
    assert json.loads(route.calls[0].request.content) == {"norad_id": 25544, "preempt": True}
    assert "preempt" not in json.loads(route.calls[1].request.content)
    assert plain.exit_code == 0, plain.output


def test_track_reads_an_aos_without_offset_as_local_time() -> None:
    naive = "2026-12-03T18:00:00"
    expected = datetime.fromisoformat(naive).astimezone().astimezone(UTC).isoformat()
    with respx.mock:
        route = respx.post(f"{BASE}/track").respond(201, json=make_status())
        result = runner.invoke(app, ["track", "25544", "--aos", naive])
    assert result.exit_code == 0, result.output
    assert json.loads(route.calls.last.request.content)["aos"] == expected


def test_track_rejects_a_malformed_aos() -> None:
    result = runner.invoke(app, ["track", "25544", "--aos", "tomorrow"])
    assert result.exit_code == 2
    assert "ISO 8601" in result.output


def test_track_busy_prints_the_error() -> None:
    with respx.mock:
        respx.post(f"{BASE}/track").respond(409, json={"detail": "a track is already running"})
        result = runner.invoke(app, ["track", "25544"])
    assert result.exit_code == 1
    assert "error: a track is already running" in result.output


def test_track_without_rotator_names_none() -> None:
    status = make_status(rotator=None)
    with respx.mock:
        respx.post(f"{BASE}/track").respond(201, json=status)
        result = runner.invoke(app, ["track", "25544"])
    assert result.stdout.strip() == state_line(status, rotator="none")


def test_track_json_passthrough() -> None:
    status = make_status()
    with respx.mock:
        respx.post(f"{BASE}/track").respond(201, json=status)
        result = runner.invoke(app, ["--json", "track", "25544"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == status


def test_stop_deletes_a_running_track() -> None:
    with respx.mock:
        respx.get(f"{BASE}/track").respond(json=make_status("tracking"))
        route = respx.delete(f"{BASE}/track").respond(204)
        result = runner.invoke(app, ["stop"])
        quiet = runner.invoke(app, ["--json", "stop"])
    assert result.exit_code == 0, result.output
    assert route.call_count == 2
    assert result.stdout.strip() == "Track stopped."
    assert quiet.exit_code == 0
    assert quiet.stdout == ""


@pytest.mark.parametrize("state", ["idle", "done", "aborted"])
def test_stop_without_a_running_track_sends_nothing(state: str) -> None:
    with respx.mock:
        respx.get(f"{BASE}/track").respond(json=make_status(state))
        route = respx.delete(f"{BASE}/track").respond(204)
        result = runner.invoke(app, ["stop"])
    assert result.exit_code == 0, result.output
    assert not route.called
    assert result.stdout.strip() == "No track running."


def test_status_prints_the_state_line() -> None:
    status = make_status("tracking")
    with respx.mock:
        respx.get(f"{BASE}/track").respond(json=status)
        result = runner.invoke(app, ["status"])
    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == state_line(status)


def test_status_when_idle_says_no_track_is_running() -> None:
    with respx.mock:
        respx.get(f"{BASE}/track").respond(json=make_status("idle"))
        result = runner.invoke(app, ["status"])
        raw = runner.invoke(app, ["--json", "status"])
    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == "No track running."
    assert json.loads(raw.stdout) == make_status("idle")


@pytest.mark.parametrize(
    ("state", "reason"), [("aborted", "stopped by operator"), ("done", "parked")]
)
def test_status_after_a_track_names_the_last_track(state: str, reason: str) -> None:
    with respx.mock:
        respx.get(f"{BASE}/track").respond(json=make_status(state, reason=reason))
        result = runner.invoke(app, ["status"])
    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == f"Last track ISS: {state}, {reason}"


def test_track_sends_the_chosen_transponder() -> None:
    with respx.mock:
        route = respx.post(f"{BASE}/track").respond(201, json=make_status())
        result = runner.invoke(app, ["track", "25544", "--transponder", "t-1"])
    assert result.exit_code == 0, result.output
    assert json.loads(route.calls.last.request.content) == {
        "norad_id": 25544,
        "transponder": "t-1",
    }


def test_status_line_names_the_radio_frequencies_while_tuning() -> None:
    status = make_status("tracking", radio_hz=(435_811_234, 145_950_321))
    with respx.mock:
        respx.get(f"{BASE}/track").respond(json=status)
        result = runner.invoke(app, ["status"])
    assert result.exit_code == 0, result.output
    expected = state_line(status) + ", down 435811234 Hz, up 145950321 Hz"
    assert result.stdout.strip() == expected


def test_status_line_names_only_the_downlink_on_a_receive_only_pass() -> None:
    status = make_status("tracking", radio_hz=(437_800_000, None))
    with respx.mock:
        respx.get(f"{BASE}/track").respond(json=status)
        result = runner.invoke(app, ["status"])
    assert result.stdout.strip() == state_line(status) + ", down 437800000 Hz"


def test_dial_patches_the_downlink_and_prints_the_state_line() -> None:
    status = make_status("tracking", radio_hz=(435_811_234, 145_950_321))
    with respx.mock:
        route = respx.patch(f"{BASE}/track/dial").respond(json=status)
        result = runner.invoke(app, ["dial", "435801000"])
        raw = runner.invoke(app, ["--json", "dial", "435801000"])
    assert result.exit_code == 0, result.output
    assert json.loads(route.calls.last.request.content) == {"f_down_sat_hz": 435_801_000}
    assert result.stdout.strip() == state_line(status) + ", down 435811234 Hz, up 145950321 Hz"
    assert json.loads(raw.stdout) == status


def test_dial_without_a_track_prints_the_error() -> None:
    with respx.mock:
        respx.patch(f"{BASE}/track/dial").respond(409, json={"detail": "no track is running"})
        result = runner.invoke(app, ["dial", "435801000"])
    assert result.exit_code == 1
    assert "error: no track is running" in result.output


def test_cal_patches_both_offsets_and_prints_the_state_line() -> None:
    status = make_status("tracking", radio_hz=(435_811_934, 145_949_721))
    with respx.mock:
        route = respx.patch(f"{BASE}/track/calibration").respond(json=status)
        result = runner.invoke(app, ["cal", "--down", "700", "--up", "-600"])
        raw = runner.invoke(app, ["--json", "cal", "--down", "700", "--up", "-600"])
    assert result.exit_code == 0, result.output
    assert json.loads(route.calls.last.request.content) == {"cal_down_hz": 700, "cal_up_hz": -600}
    assert result.stdout.strip() == state_line(status) + ", down 435811934 Hz, up 145949721 Hz"
    assert json.loads(raw.stdout) == status


def test_cal_out_of_range_prints_the_field_error() -> None:
    detail = [
        {"field": "body.cal_down_hz", "message": "Input should be less than or equal to 50000"}
    ]
    with respx.mock:
        respx.patch(f"{BASE}/track/calibration").respond(422, json={"detail": detail})
        result = runner.invoke(app, ["cal", "--down", "60000", "--up", "0"])
    assert result.exit_code == 1
    assert "error: body.cal_down_hz: Input should be less than or equal to 50000" in result.stderr


def test_cal_requires_both_offsets() -> None:
    result = runner.invoke(app, ["cal", "--down", "700"])
    assert result.exit_code == 2
    plain = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    assert "--up" in plain


def make_record(outcome: str | None, reason: str | None) -> dict[str, Any]:
    p = make_pass()
    return {
        "id": 1,
        "norad_id": 25544,
        "name": "ISS",
        "transponder_uuid": None,
        "devices": {"rotator": "rot"},
        "aos": p["aos"],
        "los": p["los"],
        "max_elevation_deg": 62.4,
        "outcome": outcome,
        "outcome_reason": reason,
        "command_count": 12,
        "retune_count": None,
    }


def test_history_table_renders() -> None:
    records = [make_record("aborted", "stopped by operator"), make_record(None, None)]
    with respx.mock:
        route = respx.get(f"{BASE}/history").respond(json=records)
        result = runner.invoke(app, ["history", "--limit", "5"], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    assert route.calls.last.request.url.params["limit"] == "5"
    for text in ("Satellite", "AOS", "LOS", "Max el", "Outcome", "Reason"):
        assert text in result.stdout
    assert local(records[0]["aos"]) in result.stdout
    assert local(records[0]["los"]) in result.stdout
    assert "62.4" in result.stdout
    assert "stopped by operator" in result.stdout
    assert "running" in result.stdout


def test_history_defaults_to_50_and_reports_an_empty_history() -> None:
    with respx.mock:
        route = respx.get(f"{BASE}/history").respond(json=[])
        result = runner.invoke(app, ["history"])
    assert route.calls.last.request.url.params["limit"] == "50"
    assert result.stdout.strip() == "No passes recorded."


def test_history_json_passthrough() -> None:
    records = [make_record("completed", "parked")]
    with respx.mock:
        respx.get(f"{BASE}/history").respond(json=records)
        result = runner.invoke(app, ["--json", "history"])
    assert json.loads(result.stdout) == records


def make_frame(raw_hex: str, norad_id: int | None, pass_id: int | None) -> dict[str, Any]:
    return {
        "id": 1,
        "pass_id": pass_id,
        "norad_id": norad_id,
        "source": "gr-sats",
        "received_at": "2026-12-04T12:30:05+00:00",
        "raw_hex": raw_hex,
        "length": len(raw_hex) // 2,
        "decoded": None,
    }


def test_telemetry_table_renders() -> None:
    long_hex = bytes(range(20)).hex()
    frames = [make_frame(long_hex, 25544, 7), make_frame("c0ffee", None, None)]
    with respx.mock:
        respx.get(f"{BASE}/telemetry").respond(json=frames)
        result = runner.invoke(app, ["telemetry"], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    for text in ("Received (UTC)", "Satellite", "Pass", "Decoder", "Bytes", "Hex"):
        assert text in result.stdout
    assert "2026-12-04 12:30:05" in result.stdout
    assert "gr-sats" in result.stdout
    assert long_hex[:32] + "…" in result.stdout
    assert long_hex[:34] not in result.stdout
    assert "c0ffee" in result.stdout
    assert "c0ffee…" not in result.stdout
    assert "25544" in result.stdout
    row = next(line for line in result.stdout.splitlines() if "c0ffee" in line)
    cells = [cell.strip() for cell in row.split("│")]
    assert cells[2:4] == ["-", "-"]


def test_telemetry_passes_pass_id_and_limit() -> None:
    with respx.mock:
        route = respx.get(f"{BASE}/telemetry").respond(json=[])
        result = runner.invoke(app, ["telemetry", "--limit", "5", "--pass-id", "9"])
    assert result.exit_code == 0, result.output
    params = route.calls.last.request.url.params
    assert params["limit"] == "5"
    assert params["pass_id"] == "9"
    assert result.stdout.strip() == "No telemetry frames recorded."


def test_telemetry_omits_pass_id_by_default_and_honours_json() -> None:
    frames = [make_frame("01", None, None)]
    with respx.mock:
        route = respx.get(f"{BASE}/telemetry").respond(json=frames)
        result = runner.invoke(app, ["--json", "telemetry"])
    assert "pass_id" not in route.calls.last.request.url.params
    assert route.calls.last.request.url.params["limit"] == "50"
    assert json.loads(result.stdout) == frames


def decoder(name: str, enabled: bool = True, state: str = "connected") -> dict[str, Any]:
    return {
        "config": {"name": name, "driver": "kiss_tcp", "enabled": enabled, "settings": {}},
        "health": {
            "state": state,
            "message": "" if enabled else "disabled",
            "since": "2026-12-04T12:00:00+00:00",
            "last_value": None,
        },
    }


def test_decoders_list_table() -> None:
    data = [decoder("gr-sats"), decoder("spare", enabled=False, state="disconnected")]
    with respx.mock:
        respx.get(f"{BASE}/decoders").respond(json=data)
        result = runner.invoke(app, ["decoders", "list"], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    for text in ("Name", "Driver", "Enabled", "State", "Message"):
        assert text in result.stdout
    assert "gr-sats" in result.stdout
    assert "kiss_tcp" in result.stdout
    assert "connected" in result.stdout
    assert "disabled" in result.stdout


def test_decoders_test_posts() -> None:
    with respx.mock:
        route = respx.post(f"{BASE}/decoders/gr-sats/test").respond(json=decoder("gr-sats"))
        result = runner.invoke(app, ["decoders", "test", "gr-sats"])
    assert result.exit_code == 0, result.output
    assert route.called
    assert result.stdout.strip() == "gr-sats: connected"


def test_decoders_test_unknown_reports_the_error() -> None:
    with respx.mock:
        respx.post(f"{BASE}/decoders/nope/test").respond(404, json={"detail": "unknown decoder"})
        result = runner.invoke(app, ["decoders", "test", "nope"])
    assert result.exit_code == 1
    assert "error: unknown decoder" in result.stderr


def test_help_lists_every_command() -> None:
    result = runner.invoke(app, ["--help"])
    for name in (
        "serve",
        "demo",
        "passes",
        "sats",
        "sources",
        "devices",
        "rotor",
        "radio",
        "track",
        "stop",
        "status",
        "history",
        "telemetry",
        "decoders",
    ):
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
    assert "exposed to DNS rebinding" in result.stderr
    assert fake_uvicorn.calls[0]["host"] == "0.0.0.0"
    assert fake_uvicorn.calls[0]["port"] == 8730


def test_serve_omits_rebinding_warning_when_hosts_are_listed(
    tmp_path: Path, fake_uvicorn: _FakeUvicorn
) -> None:
    (tmp_path / "stams.toml").write_text('[server]\nallowed_hosts = ["station.lan"]\n')
    result = runner.invoke(app, ["serve", "--bind", "0.0.0.0:8730", "--data-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "DNS rebinding" not in result.stderr


def test_serve_names_the_web_ui_when_it_is_built(
    tmp_path: Path, fake_uvicorn: _FakeUvicorn, monkeypatch: pytest.MonkeyPatch
) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text('<div id="root"></div>')
    monkeypatch.setattr("stams.api.app.WEB_DIST", dist)
    result = runner.invoke(app, ["serve", "--data-dir", str(tmp_path / "data")])
    assert result.exit_code == 0, result.output
    assert "Web UI: http://127.0.0.1:8730/" in result.stderr


def test_serve_reports_not_built_for_a_dist_without_index(
    tmp_path: Path, fake_uvicorn: _FakeUvicorn, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "dist").mkdir()
    monkeypatch.setattr("stams.api.app.WEB_DIST", tmp_path / "dist")
    result = runner.invoke(app, ["serve", "--data-dir", str(tmp_path / "data")])
    assert result.exit_code == 0, result.output
    assert "Web UI: not built" in result.stderr


@pytest.mark.parametrize("host", ["0.0.0.0", "::"])
def test_serve_wildcard_bind_names_localhost_in_the_url(
    tmp_path: Path, fake_uvicorn: _FakeUvicorn, monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text('<div id="root"></div>')
    monkeypatch.setattr("stams.api.app.WEB_DIST", dist)
    bind = f"[{host}]:8730" if ":" in host else f"{host}:8730"
    result = runner.invoke(app, ["serve", "--data-dir", str(tmp_path / "data"), "--bind", bind])
    assert result.exit_code == 0, result.output
    assert "Web UI: http://localhost:8730/ (all interfaces)" in result.stderr


def test_serve_points_to_api_docs_when_the_web_ui_is_not_built(
    tmp_path: Path, fake_uvicorn: _FakeUvicorn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("stams.api.app.WEB_DIST", tmp_path / "missing")
    result = runner.invoke(app, ["serve", "--data-dir", str(tmp_path / "data")])
    assert result.exit_code == 0, result.output
    assert "Web UI: not built; API docs at http://127.0.0.1:8730/api/docs" in result.stderr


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
    assert [(d["name"], d["driver"]) for d in config["decoders"]] == [("decoder", "sim")]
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
        service = parked_service(data_dir, http_client=http)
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


def bundled_norad_ids() -> list[int]:
    csv_text = (resources.files("stams") / "demo_elements.csv").read_text(encoding="utf-8")
    return [int(row["NORAD_CAT_ID"]) for row in csv.DictReader(io.StringIO(csv_text))]


@pytest.mark.parametrize("norad_id", bundled_norad_ids())
def test_demo_seeds_transponders_for_every_bundled_satellite(
    tmp_path: Path, fake_uvicorn: _FakeUvicorn, norad_id: int
) -> None:
    result = runner.invoke(app, ["demo", "--data-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output

    async def stored() -> list[Transponder]:
        db = await open_db(tmp_path / "stams.db")
        try:
            return await CatalogStore(db).transponders_for(norad_id)
        finally:
            await db.close()

    assert asyncio.run(stored())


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


def test_history_limit_outside_1_to_500_is_refused() -> None:
    result = runner.invoke(app, ["history", "--limit", "0"])
    assert result.exit_code == 2


def test_track_accepts_the_aos_as_printed_by_passes() -> None:
    printed = "2026-12-03 19:01:38"
    expected = datetime.fromisoformat(printed).astimezone().astimezone(UTC).isoformat()
    with respx.mock:
        route = respx.post(f"{BASE}/track").respond(201, json=make_status())
        result = runner.invoke(app, ["track", "25544", "--aos", printed])
    assert result.exit_code == 0, result.output
    assert json.loads(route.calls.last.request.content)["aos"] == expected


def make_row(
    name: str = "ISS", norad_id: int = 25544, status: str = "queued", reason: str | None = None
) -> dict[str, Any]:
    return {**make_pass(name), "norad_id": norad_id, "status": status, "reason": reason}


def test_schedule_prints_table() -> None:
    rows = [make_row(), make_row("AO-7", 7530, "skipped", "overlaps ISS")]
    with respx.mock:
        respx.get(f"{BASE}/schedule").respond(json=rows)
        result = runner.invoke(app, ["schedule"])
    assert result.exit_code == 0, result.output
    for text in ("AOS (UTC)", "SATELLITE", "MAX EL", "STATUS", "REASON"):
        assert text in result.stdout
    assert "2026-12-03T18:00:00Z" in result.stdout
    assert "62.4" in result.stdout
    assert "queued" in result.stdout
    assert "overlaps ISS" in result.stdout


def test_schedule_aos_cell_feeds_force_aos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "America/Chicago")
    time.tzset()
    try:
        check_aos_cell_round_trip()
    finally:
        monkeypatch.undo()
        time.tzset()


def check_aos_cell_round_trip() -> None:
    aos = datetime(2026, 12, 3, 18, 0, 37, tzinfo=UTC)
    row = {**make_row(), "aos": aos.isoformat()}
    with respx.mock:
        respx.get(f"{BASE}/schedule").respond(json=[row])
        route = respx.post(f"{BASE}/schedule/force").respond(json=make_row(status="forced"))
        table = runner.invoke(app, ["schedule"])
        printed = re.search(r"\d{4}-\d\d-\d\dT\S+", table.stdout)
        assert printed is not None, table.stdout
        result = runner.invoke(app, ["schedule", "force", "25544", "--aos", printed.group()])
    assert result.exit_code == 0, result.output
    sent = datetime.fromisoformat(json.loads(route.calls.last.request.content)["aos"])
    assert sent == aos


def test_schedule_json_passthrough() -> None:
    rows = [make_row()]
    with respx.mock:
        respx.get(f"{BASE}/schedule").respond(json=rows)
        result = runner.invoke(app, ["--json", "schedule"])
    assert json.loads(result.stdout) == rows


def test_schedule_force_sends_request() -> None:
    row = make_row(status="forced")
    with respx.mock:
        route = respx.post(f"{BASE}/schedule/force").respond(json=row)
        result = runner.invoke(
            app, ["schedule", "force", "25544", "--aos", "2026-12-03T18:00:00+00:00"]
        )
    assert result.exit_code == 0, result.output
    assert json.loads(route.calls.last.request.content) == {
        "norad_id": 25544,
        "aos": "2026-12-03T18:00:00+00:00",
        "forced": True,
    }
    assert "forced" in result.stdout


def set_cli_now(monkeypatch: pytest.MonkeyPatch, now: datetime) -> None:
    monkeypatch.setattr("stams.cli.main._now", lambda: now)


def test_schedule_force_without_aos_picks_the_first_open_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_cli_now(monkeypatch, datetime(2026, 12, 3, 17, 0, tzinfo=UTC))
    later = {**make_row(), "aos": "2026-12-03T20:00:00+00:00"}
    rows = [
        make_row(status="done"),
        make_row("AO-7", 7530),
        {**make_row(status="running"), "aos": "2026-12-03T19:00:00+00:00"},
        later,
    ]
    with respx.mock:
        respx.get(f"{BASE}/schedule").respond(json=rows)
        route = respx.post(f"{BASE}/schedule/force").respond(json=later)
        result = runner.invoke(app, ["schedule", "force", "25544"])
    assert result.exit_code == 0, result.output
    assert json.loads(route.calls.last.request.content)["aos"] == later["aos"]


def test_schedule_force_without_aos_passes_over_an_ended_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_cli_now(monkeypatch, datetime(2026, 12, 3, 18, 30, tzinfo=UTC))
    later = {
        **make_row(),
        "aos": "2026-12-03T20:00:00+00:00",
        "los": "2026-12-03T20:10:05+00:00",
    }
    rows = [make_row(status="queued"), make_row(status="skipped", reason="overlaps AO-7"), later]
    with respx.mock:
        respx.get(f"{BASE}/schedule").respond(json=rows)
        route = respx.post(f"{BASE}/schedule/force").respond(json=later)
        result = runner.invoke(app, ["schedule", "force", "25544"])
    assert result.exit_code == 0, result.output
    assert json.loads(route.calls.last.request.content)["aos"] == later["aos"]


def test_schedule_force_without_aos_fails_when_every_pass_has_ended(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_cli_now(monkeypatch, datetime(2026, 12, 3, 18, 10, 5, tzinfo=UTC))
    with respx.mock:
        respx.get(f"{BASE}/schedule").respond(json=[make_row(status="queued")])
        route = respx.post(f"{BASE}/schedule/force").respond(json=make_row())
        result = runner.invoke(app, ["schedule", "force", "25544"])
    assert result.exit_code == 1
    assert "no open pass of satellite 25544" in result.output
    assert not route.called


def test_schedule_unforce_picks_the_forced_pass() -> None:
    forced = {**make_row(status="forced"), "aos": "2026-12-03T20:00:00+00:00"}
    rows = [make_row(status="done"), make_row(status="queued"), forced]
    with respx.mock:
        respx.get(f"{BASE}/schedule").respond(json=rows)
        route = respx.post(f"{BASE}/schedule/force").respond(json=make_row())
        result = runner.invoke(app, ["schedule", "unforce", "25544"])
    assert result.exit_code == 0, result.output
    assert json.loads(route.calls.last.request.content) == {
        "norad_id": 25544,
        "aos": forced["aos"],
        "forced": False,
    }


def test_schedule_unforce_without_a_forced_pass_fails() -> None:
    with respx.mock:
        respx.get(f"{BASE}/schedule").respond(json=[make_row(status="queued")])
        route = respx.post(f"{BASE}/schedule/force").respond(json=make_row())
        result = runner.invoke(app, ["schedule", "unforce", "25544"])
    assert result.exit_code == 1
    assert "no forced pass of satellite 25544" in result.output
    assert not route.called


def test_schedule_force_without_an_open_pass_fails() -> None:
    with respx.mock:
        respx.get(f"{BASE}/schedule").respond(json=[make_row(status="done")])
        route = respx.post(f"{BASE}/schedule/force").respond(json=make_row())
        result = runner.invoke(app, ["schedule", "force", "25544"])
    assert result.exit_code == 1
    assert "no open pass of satellite 25544" in result.output
    assert not route.called


@pytest.mark.parametrize(("word", "flag"), [("on", True), ("off", False)])
def test_auto_patches_settings(word: str, flag: bool) -> None:
    with respx.mock:
        route = respx.patch(f"{BASE}/settings").respond(json={})
        result = runner.invoke(app, ["auto", word])
    assert result.exit_code == 0, result.output
    assert json.loads(route.calls.last.request.content) == {"scheduler": {"auto": flag}}
    assert result.stdout.strip() == f"auto {word}"


def test_auto_rejects_other_words() -> None:
    result = runner.invoke(app, ["auto", "maybe"])
    assert result.exit_code == 2


def test_status_shows_origin() -> None:
    status = {**make_status("tracking"), "origin": "scheduler"}
    with respx.mock:
        respx.get(f"{BASE}/track").respond(json=status)
        result = runner.invoke(app, ["status"])
    assert result.exit_code == 0, result.output
    assert "tracking (scheduler)," in result.stdout
