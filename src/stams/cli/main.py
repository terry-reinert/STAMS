"""The ``stams`` command: run the server, or control a running one over HTTP."""

import asyncio
import functools
import json
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.table import Table

from stams.cli.client import ApiClient, ApiError
from stams.cli.server import (
    DEFAULT_BIND,
    check_settings,
    demo_settings,
    fail,
    run_server,
    seed_demo_data,
)
from stams.config import default_data_dir, save_settings
from stams.drivers.radio import Mode, Vfo
from stams.scheduler.schedule import ScheduleStatus
from stams.service import Service
from stams.tracker.status import ACTIVE_STATES, TrackState

DEFAULT_URL = "http://127.0.0.1:8730"
STALE_FOOTNOTE = "* elements older than 30 days"
NO_TRACK = "No track running."

app = typer.Typer(no_args_is_help=True, help="Control a STAMS satellite ground station.")
schedule = typer.Typer(
    help="Show the pass schedule, and force or withdraw passes.",
    invoke_without_command=True,
)
sats = typer.Typer(no_args_is_help=True, help="List satellites and choose which are tracked.")
sources = typer.Typer(no_args_is_help=True, help="Inspect and control orbital data sources.")
devices = typer.Typer(no_args_is_help=True, help="List and test radios and rotators.")
rotor = typer.Typer(no_args_is_help=True, help="Point a rotator.")
radio = typer.Typer(no_args_is_help=True, help="Tune a radio.")
decoders = typer.Typer(no_args_is_help=True, help="List and test telemetry decoders.")
app.add_typer(schedule, name="schedule")
app.add_typer(sats, name="sats")
app.add_typer(sources, name="sources")
app.add_typer(devices, name="devices")
app.add_typer(rotor, name="rotor")
app.add_typer(radio, name="radio")
app.add_typer(decoders, name="decoders")

DataDirOption = Annotated[
    Path | None, typer.Option(help="Directory for the database and stams.toml.")
]
Norad = Annotated[int, typer.Argument(help="Satellite catalog number.")]
DeviceName = Annotated[str, typer.Argument(help="Device name from `stams devices list`.")]
SourceName = Annotated[str, typer.Argument(help="Source name from `stams sources status`.")]
DecoderName = Annotated[str, typer.Argument(help="Decoder name from `stams decoders list`.")]
FRAME_PREVIEW_BYTES = 16


@dataclass(frozen=True)
class CliContext:
    """Global options shared by every client command."""

    url: str
    json_output: bool


def _handled[**P, R](command: Callable[P, R]) -> Callable[P, R]:
    """Print an ``ApiError`` as ``error: <detail>`` and exit with status 1."""

    @functools.wraps(command)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return command(*args, **kwargs)
        except ApiError as err:
            typer.echo(f"error: {err.detail}", err=True)
            raise typer.Exit(1) from err

    return wrapper


@app.callback()
def global_options(
    ctx: typer.Context,
    url: Annotated[str, typer.Option(help="Base URL of the running STAMS server.")] = DEFAULT_URL,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print the raw API response as JSON.")
    ] = False,
) -> None:
    """Control a STAMS satellite ground station."""
    ctx.obj = CliContext(url=url, json_output=json_output)


def _api(ctx: typer.Context) -> ApiClient:
    return ApiClient(ctx.obj.url)


def _emit(ctx: typer.Context, data: Any, render: Callable[[Any], None]) -> None:
    if ctx.obj.json_output:
        typer.echo(json.dumps(data, indent=2))
    else:
        render(data)


def _confirm(ctx: typer.Context, message: str) -> None:
    if not ctx.obj.json_output:
        typer.echo(message)


def _print_table(title: str, columns: list[str], rows: list[list[str]]) -> None:
    table = Table(title=title)
    for column in columns:
        table.add_column(column)
    for row in rows:
        table.add_row(*row)
    Console().print(table)


def _when(value: str | None) -> str:
    if value is None:
        return "never"
    return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M")


def _duration(seconds: float) -> str:
    minutes, secs = divmod(round(seconds), 60)
    return f"{minutes}:{secs:02d}"


def _yes_no(flag: bool) -> str:
    return "yes" if flag else "no"


def _local(value: str) -> str:
    return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M:%S")


@app.command()
@_handled
def passes(
    ctx: typer.Context,
    hours: Annotated[float, typer.Option(help="Window length in hours.")] = 24,
    min_el: Annotated[float, typer.Option(help="Hide passes peaking below this elevation.")] = 10,
) -> None:
    """Show upcoming passes of enabled satellites."""
    with _api(ctx) as api:
        data = api.get("/passes", hours=hours, min_elevation=min_el)
    _emit(ctx, data, lambda d: _render_passes(d, hours, min_el))


def _render_passes(data: list[dict[str, Any]], hours: float, min_el: float) -> None:
    if not data:
        typer.echo(f"No passes in the next {hours:g} hours above {min_el:g} degrees.")
        return
    rows = []
    for p in data:
        aos = datetime.fromisoformat(p["aos"])
        rows.append(
            [
                p["name"] + ("*" if p["stale"] else ""),
                _local(p["aos"]),
                aos.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S"),
                _duration(p["duration_s"]),
                f"{p['max_elevation_deg']:.1f}",
                _yes_no(p["trackable"]),
            ]
        )
    columns = ["Satellite", "AOS (local)", "AOS (UTC)", "Duration", "Max el", "Trackable"]
    _print_table("Upcoming passes", columns, rows)
    if any(p["stale"] for p in data):
        typer.echo(STALE_FOOTNOTE)


def _aos_body(norad_id: int, aos: str | None) -> dict[str, Any]:
    body: dict[str, Any] = {"norad_id": norad_id}
    if aos is None:
        return body
    try:
        when = datetime.fromisoformat(aos)
    except ValueError as err:
        raise typer.BadParameter(f"{aos!r} is not an ISO 8601 time", param_hint="--aos") from err
    body["aos"] = when.astimezone(UTC).isoformat()
    return body


def _running(status: dict[str, Any]) -> bool:
    return TrackState(status["state"]) in ACTIVE_STATES


def _render_track(status: dict[str, Any]) -> None:
    if status["state"] == TrackState.IDLE:
        typer.echo(NO_TRACK)
        return
    if not _running(status):
        typer.echo(f"Last track {status['name']}: {status['state']}, {status['reason']}")
        return
    line = (
        f"Tracking {status['name']}: {status['state']} ({status['origin']}), "
        f"AOS {_local(status['aos'])}, LOS {_local(status['los'])}, "
        f"rotator {status['rotator'] or 'none'}"
    )
    if status["f_down_radio"] is not None:
        line += f", down {status['f_down_radio']} Hz"
    if status["f_up_radio"] is not None:
        line += f", up {status['f_up_radio']} Hz"
    typer.echo(line)


@app.command()
@_handled
def track(
    ctx: typer.Context,
    norad_id: Norad,
    aos: Annotated[
        str | None,
        typer.Option(
            help="AOS of the pass to track, ISO 8601; local time when it has no offset. "
            "Defaults to the next pass."
        ),
    ] = None,
    transponder: Annotated[
        str | None,
        typer.Option(help="Uuid of the transponder to work. Defaults to the satellite's default."),
    ] = None,
    preempt: Annotated[
        bool, typer.Option(help="Stop a track the scheduler started and track this pass instead.")
    ] = False,
) -> None:
    """Track a pass of a satellite with its rotator, Doppler-tuning its radios."""
    body = _aos_body(norad_id, aos)
    if transponder is not None:
        body["transponder"] = transponder
    if preempt:
        body["preempt"] = True
    with _api(ctx) as api:
        data = api.post("/track", body)
    _emit(ctx, data, _render_track)


@app.command()
@_handled
def dial(
    ctx: typer.Context,
    hz: Annotated[int, typer.Argument(help="Satellite-frame downlink in hertz.")],
) -> None:
    """Move the running track's downlink in the satellite frame; the radios follow."""
    with _api(ctx) as api:
        data = api.patch("/track/dial", {"f_down_sat_hz": hz})
    _emit(ctx, data, _render_track)


@app.command()
@_handled
def cal(
    ctx: typer.Context,
    down: Annotated[int, typer.Option(help="Receive offset in hertz.")],
    up: Annotated[int, typer.Option(help="Transmit offset in hertz.")],
) -> None:
    """Set and save radio offsets for the running track's transponder."""
    with _api(ctx) as api:
        data = api.patch("/track/calibration", {"cal_down_hz": down, "cal_up_hz": up})
    _emit(ctx, data, _render_track)


@app.command()
@_handled
def stop(ctx: typer.Context) -> None:
    """Abort the running track and halt its rotator."""
    with _api(ctx) as api:
        if not _running(api.get("/track")):
            _confirm(ctx, NO_TRACK)
            return
        api.delete("/track")
    _confirm(ctx, "Track stopped.")


@app.command()
@_handled
def status(ctx: typer.Context) -> None:
    """Show the current track."""
    with _api(ctx) as api:
        data = api.get("/track")
    _emit(ctx, data, _render_track)


def _render_history(data: list[dict[str, Any]]) -> None:
    if not data:
        typer.echo("No passes recorded.")
        return
    rows = [
        [
            r["name"],
            _local(r["aos"]),
            _local(r["los"]),
            f"{r['max_elevation_deg']:.1f}",
            r["outcome"] or "running",
            r["outcome_reason"] or "",
        ]
        for r in data
    ]
    columns = ["Satellite", "AOS", "LOS", "Max el", "Outcome", "Reason"]
    _print_table("Pass history", columns, rows)


@app.command()
@_handled
def history(
    ctx: typer.Context,
    limit: Annotated[int, typer.Option(min=1, max=500, help="Most passes to show.")] = 50,
) -> None:
    """List tracked passes, newest first, with how each one ended."""
    with _api(ctx) as api:
        data = api.get("/history", limit=limit)
    _emit(ctx, data, _render_history)


def _hex_preview(raw_hex: str) -> str:
    cut = FRAME_PREVIEW_BYTES * 2
    return raw_hex[:cut] + ("…" if len(raw_hex) > cut else "")


def _render_telemetry(data: list[dict[str, Any]]) -> None:
    if not data:
        typer.echo("No telemetry frames recorded.")
        return
    rows = [
        [
            datetime.fromisoformat(r["received_at"]).astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S"),
            "-" if r["norad_id"] is None else str(r["norad_id"]),
            "-" if r["pass_id"] is None else str(r["pass_id"]),
            r["source"],
            str(r["length"]),
            _hex_preview(r["raw_hex"]),
        ]
        for r in data
    ]
    columns = ["Received (UTC)", "Satellite", "Pass", "Decoder", "Bytes", "Hex"]
    _print_table("Telemetry", columns, rows)


@app.command()
@_handled
def telemetry(
    ctx: typer.Context,
    limit: Annotated[int, typer.Option(min=1, max=500, help="Most frames to show.")] = 50,
    pass_id: Annotated[
        int | None, typer.Option(min=1, help="Show only the frames of this pass id.")
    ] = None,
) -> None:
    """List stored telemetry frames, newest first."""
    params: dict[str, Any] = {"limit": limit}
    if pass_id is not None:
        params["pass_id"] = pass_id
    with _api(ctx) as api:
        data = api.get("/telemetry", **params)
    _emit(ctx, data, _render_telemetry)


def _utc(value: str) -> str:
    return datetime.fromisoformat(value).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _render_schedule(data: list[dict[str, Any]]) -> None:
    rows = [
        [
            _utc(r["aos"]),
            r["name"],
            f"{r['max_elevation_deg']:.1f}",
            r["status"],
            r["reason"] or "",
        ]
        for r in data
    ]
    columns = ["AOS (UTC)", "SATELLITE", "MAX EL", "STATUS", "REASON"]
    _print_table("Pass schedule", columns, rows)


@schedule.callback()
@_handled
def schedule_table(ctx: typer.Context) -> None:
    """Show the pass schedule: each predicted pass and what the scheduler will do with it."""
    if ctx.invoked_subcommand is not None:
        return
    with _api(ctx) as api:
        data = api.get("/schedule")
    _emit(ctx, data, _render_schedule)


def _now() -> datetime:
    return datetime.now(UTC)


_FORCEABLE = frozenset(
    {
        ScheduleStatus.CANDIDATE,
        ScheduleStatus.QUEUED,
        ScheduleStatus.SKIPPED,
        ScheduleStatus.FORCED,
    }
)


def _open(row: dict[str, Any], now: datetime) -> bool:
    """Whether a row is a pass a force can still target: not started and not yet over."""
    started = ScheduleStatus(row["status"]) not in _FORCEABLE
    return not started and datetime.fromisoformat(row["los"]) > now


def _pick_aos(rows: list[dict[str, Any]], norad_id: int, forced: bool) -> str:
    """Return the AOS of the pass a force or unforce without ``--aos`` targets.

    A force targets the satellite's first pass that is not running, done, or over; an
    unforce targets its first forced pass.
    """
    now = _now()
    for r in rows:
        if r["norad_id"] != norad_id:
            continue
        is_forced = ScheduleStatus(r["status"]) is ScheduleStatus.FORCED
        if _open(r, now) if forced else is_forced:
            return r["aos"]
    kind = "open" if forced else "forced"
    typer.echo(f"error: no {kind} pass of satellite {norad_id}", err=True)
    raise typer.Exit(1)


def _force(ctx: typer.Context, norad_id: int, aos: str | None, forced: bool) -> None:
    with _api(ctx) as api:
        if aos is None:
            aos = _pick_aos(api.get("/schedule"), norad_id, forced)
        body = {**_aos_body(norad_id, aos), "forced": forced}
        data = api.post("/schedule/force", body)
    _emit(ctx, data, lambda row: _render_schedule([row]))


AosOption = Annotated[
    str | None,
    typer.Option(
        help="AOS of the pass, ISO 8601; local time when it has no offset. "
        "Defaults to the satellite's first pass that is not running, done, or over."
    ),
]


@schedule.command("force")
@_handled
def schedule_force(ctx: typer.Context, norad_id: Norad, aos: AosOption = None) -> None:
    """Track a pass even when the scheduler would skip it."""
    _force(ctx, norad_id, aos, forced=True)


@schedule.command("unforce")
@_handled
def schedule_unforce(ctx: typer.Context, norad_id: Norad, aos: AosOption = None) -> None:
    """Withdraw the force from a pass."""
    _force(ctx, norad_id, aos, forced=False)


class Switch(StrEnum):
    """The words ``stams auto`` accepts."""

    ON = "on"
    OFF = "off"


@app.command()
@_handled
def auto(ctx: typer.Context, switch: Annotated[Switch, typer.Argument(help="on or off.")]) -> None:
    """Turn unattended tracking of scheduled passes on or off."""
    with _api(ctx) as api:
        data = api.patch("/settings", {"scheduler": {"auto": switch is Switch.ON}})
    _emit(ctx, data, lambda _: typer.echo(f"auto {switch}"))


@sats.command("list")
@_handled
def sats_list(ctx: typer.Context) -> None:
    """List known satellites."""
    with _api(ctx) as api:
        data = api.get("/satellites")
    _emit(ctx, data, _render_sats)


def _render_sats(data: list[dict[str, Any]]) -> None:
    rows = [
        [
            str(s["norad_id"]),
            s["name"],
            _yes_no(s["enabled"]),
            _yes_no(s["trackable"]),
            _when(s["epoch"]),
        ]
        for s in data
    ]
    _print_table("Satellites", ["NORAD", "Name", "Enabled", "Trackable", "Epoch"], rows)


def _set_enabled(ctx: typer.Context, norad_id: int, enabled: bool) -> None:
    with _api(ctx) as api:
        data = api.patch(f"/satellites/{norad_id}", {"enabled": enabled})
    state = "enabled" if data["enabled"] else "disabled"
    _emit(ctx, data, lambda d: typer.echo(f"{d['norad_id']} {d['name']} {state}"))


@sats.command("enable")
@_handled
def sats_enable(ctx: typer.Context, norad_id: Norad) -> None:
    """Include a satellite in pass predictions."""
    _set_enabled(ctx, norad_id, True)


@sats.command("disable")
@_handled
def sats_disable(ctx: typer.Context, norad_id: Norad) -> None:
    """Exclude a satellite from pass predictions."""
    _set_enabled(ctx, norad_id, False)


def _render_sources(data: list[dict[str, Any]]) -> None:
    rows = [
        [s["name"], _when(s["last_ok"]), s["last_error"] or "", _yes_no(s["halted"])] for s in data
    ]
    _print_table("Sources", ["Name", "Last OK", "Last error", "Halted"], rows)


@sources.command("status")
@_handled
def sources_status(ctx: typer.Context) -> None:
    """Show when each source last succeeded and whether it has halted."""
    with _api(ctx) as api:
        data = api.get("/sources")
    _emit(ctx, data, _render_sources)


@sources.command("refresh")
@_handled
def sources_refresh(ctx: typer.Context, name: SourceName) -> None:
    """Fetch a source now, ignoring its interval but not a halt."""
    with _api(ctx) as api:
        data = api.post(f"/sources/{name}/refresh")
    _emit(ctx, data, lambda d: _render_sources([d]))


@sources.command("clear")
@_handled
def sources_clear(ctx: typer.Context, name: SourceName) -> None:
    """Clear a source's halt so it is fetched again."""
    with _api(ctx) as api:
        data = api.post(f"/sources/{name}/clear")
    _emit(ctx, data, lambda d: _render_sources([d]))


def _render_devices(data: list[dict[str, Any]]) -> None:
    rows = [
        [
            d["config"]["name"],
            d["config"]["driver"],
            ", ".join(d["config"]["roles"]),
            d["health"]["state"],
            d["health"]["message"],
        ]
        for d in data
    ]
    _print_table("Devices", ["Name", "Driver", "Roles", "State", "Message"], rows)


@devices.command("list")
@_handled
def devices_list(ctx: typer.Context) -> None:
    """List devices with their connection state."""
    with _api(ctx) as api:
        data = api.get("/devices")
    _emit(ctx, data, _render_devices)


@devices.command("test")
@_handled
def devices_test(ctx: typer.Context, name: DeviceName) -> None:
    """Reconnect a device and show its health."""
    with _api(ctx) as api:
        data = api.post(f"/devices/{name}/test")
    _emit(ctx, data, lambda d: typer.echo(f"{name}: {d['state']} {d['message']}".rstrip()))


def _render_decoders(data: list[dict[str, Any]]) -> None:
    rows = [
        [
            d["config"]["name"],
            d["config"]["driver"],
            _yes_no(d["config"]["enabled"]),
            d["health"]["state"],
            " ".join(filter(None, [d["health"]["message"], d["health"]["last_value"]])),
        ]
        for d in data
    ]
    _print_table("Decoders", ["Name", "Driver", "Enabled", "State", "Message"], rows)


@decoders.command("list")
@_handled
def decoders_list(ctx: typer.Context) -> None:
    """List telemetry decoders with their connection state."""
    with _api(ctx) as api:
        data = api.get("/decoders")
    _emit(ctx, data, _render_decoders)


@decoders.command("test")
@_handled
def decoders_test(ctx: typer.Context, name: DecoderName) -> None:
    """Reconnect a decoder and show its health."""
    with _api(ctx) as api:
        data = api.post(f"/decoders/{name}/test")
    _emit(
        ctx,
        data,
        lambda d: typer.echo(f"{name}: {d['health']['state']} {d['health']['message']}".rstrip()),
    )


@rotor.command("pos")
@_handled
def rotor_pos(ctx: typer.Context, name: DeviceName) -> None:
    """Read the rotator's current position in the antenna frame."""
    with _api(ctx) as api:
        data = api.get(f"/devices/{name}/position")
    _emit(
        ctx,
        data,
        lambda p: typer.echo(f"{name}: az {p['azimuth_deg']:.1f} el {p['elevation_deg']:.1f}"),
    )


@rotor.command("goto")
@_handled
def rotor_goto(
    ctx: typer.Context,
    name: DeviceName,
    az: Annotated[float, typer.Argument(help="Azimuth in degrees.")],
    el: Annotated[float, typer.Argument(help="Elevation in degrees.")],
) -> None:
    """Point the rotator at an azimuth and elevation in the antenna frame."""
    with _api(ctx) as api:
        api.post(f"/devices/{name}/rotor", {"azimuth_deg": az, "elevation_deg": el})
    _confirm(ctx, f"{name}: pointing at az {az:g} el {el:g}")


@rotor.command("park")
@_handled
def rotor_park(ctx: typer.Context, name: DeviceName) -> None:
    """Send the rotator to its home position."""
    with _api(ctx) as api:
        api.post(f"/devices/{name}/park")
    _confirm(ctx, f"{name}: parking")


@radio.command("freq")
@_handled
def radio_freq(
    ctx: typer.Context,
    name: DeviceName,
    vfo: Annotated[Vfo, typer.Argument(help="VFO to tune.")],
    hz: Annotated[int, typer.Argument(help="Frequency in hertz.")],
) -> None:
    """Tune a radio VFO."""
    with _api(ctx) as api:
        api.post(f"/devices/{name}/frequency", {"vfo": vfo.value, "hz": hz})
    _confirm(ctx, f"{name}: {vfo.value} tuned to {hz} Hz")


@radio.command("mode")
@_handled
def radio_mode(
    ctx: typer.Context,
    name: DeviceName,
    vfo: Annotated[Vfo, typer.Argument(help="VFO to change.")],
    mode: Annotated[Mode, typer.Argument(help="Operating mode.")],
) -> None:
    """Set a radio VFO's operating mode."""
    with _api(ctx) as api:
        api.post(f"/devices/{name}/mode", {"vfo": vfo.value, "mode": mode.value})
    _confirm(ctx, f"{name}: {vfo.value} set to {mode.value}")


@app.command()
def serve(
    data_dir: DataDirOption = None,
    bind: Annotated[
        str | None, typer.Option(help="HOST:PORT to listen on; defaults to the saved setting.")
    ] = None,
) -> None:
    """Run the STAMS server."""
    directory = data_dir or default_data_dir()
    saved = check_settings(directory)
    run_server(Service(directory), bind or saved)


@app.command()
def demo(
    data_dir: DataDirOption = None,
    bind: Annotated[str, typer.Option(help="HOST:PORT to listen on.")] = DEFAULT_BIND,
) -> None:
    """Run a self-contained demo: simulated radios and rotator, no network access."""
    directory = data_dir or Path(tempfile.mkdtemp(prefix="stams-demo-"))
    config_path = directory / "stams.toml"
    if config_path.exists():
        raise fail(f"{config_path} exists; demo will not overwrite it")
    directory.mkdir(parents=True, exist_ok=True)
    norad_ids = asyncio.run(seed_demo_data(directory / "stams.db"))
    save_settings(demo_settings(norad_ids), config_path)
    typer.echo(f"Demo data directory: {directory}", err=True)
    check_settings(directory)
    run_server(Service(directory), bind)
