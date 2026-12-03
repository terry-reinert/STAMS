"""The ``stams`` command: run the server, or control a running one over HTTP."""

import asyncio
import functools
import json
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Annotated, Any

import typer
import uvicorn
from rich.console import Console
from rich.table import Table

from stams.api.app import create_app
from stams.catalog.omm import parse_omm_csv
from stams.catalog.store import CatalogStore
from stams.cli.client import ApiClient, ApiError
from stams.config import (
    DEFAULT_SOURCES,
    ConfigError,
    DeviceConfig,
    Location,
    RolesConfig,
    SatelliteConfig,
    Settings,
    SourceConfig,
    default_data_dir,
    load_settings,
    save_settings,
)
from stams.db import open_db
from stams.drivers.radio import Mode, Role, Vfo
from stams.service import Service

DEFAULT_URL = "http://127.0.0.1:8730"
DEFAULT_BIND = "127.0.0.1:8730"
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
STALE_FOOTNOTE = "* elements older than 30 days"

app = typer.Typer(no_args_is_help=True, help="Control a STAMS satellite ground station.")
sats = typer.Typer(no_args_is_help=True, help="List satellites and choose which are tracked.")
sources = typer.Typer(no_args_is_help=True, help="Inspect and control orbital data sources.")
devices = typer.Typer(no_args_is_help=True, help="List and test radios and rotators.")
rotor = typer.Typer(no_args_is_help=True, help="Point a rotator.")
radio = typer.Typer(no_args_is_help=True, help="Tune a radio.")
app.add_typer(sats, name="sats")
app.add_typer(sources, name="sources")
app.add_typer(devices, name="devices")
app.add_typer(rotor, name="rotor")
app.add_typer(radio, name="radio")

DataDirOption = Annotated[
    Path | None, typer.Option(help="Directory for the database and stams.toml.")
]
Norad = Annotated[int, typer.Argument(help="Satellite catalog number.")]
DeviceName = Annotated[str, typer.Argument(help="Device name from `stams devices list`.")]
SourceName = Annotated[str, typer.Argument(help="Source name from `stams sources status`.")]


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
    _emit(ctx, data, _render_passes)


def _render_passes(data: list[dict[str, Any]]) -> None:
    rows = []
    for p in data:
        aos = datetime.fromisoformat(p["aos"])
        rows.append(
            [
                p["name"] + ("*" if p["stale"] else ""),
                aos.astimezone().strftime("%Y-%m-%d %H:%M:%S"),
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


@rotor.command("pos")
@_handled
def rotor_pos(ctx: typer.Context, name: DeviceName) -> None:
    """Show the rotator's last reported position."""
    with _api(ctx) as api:
        found = api.get("/devices")
    match = next((d for d in found if d["config"]["name"] == name), None)
    if match is None:
        raise ApiError(404, f"unknown device {name!r}")
    health = match["health"]
    _emit(ctx, health, lambda h: typer.echo(f"{name}: {h['last_value'] or 'no position reported'}"))


@rotor.command("goto")
@_handled
def rotor_goto(
    ctx: typer.Context,
    name: DeviceName,
    az: Annotated[float, typer.Argument(help="Azimuth in degrees.")],
    el: Annotated[float, typer.Argument(help="Elevation in degrees.")],
) -> None:
    """Point the rotator at an azimuth and elevation."""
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


def _fail(message: str) -> typer.Exit:
    typer.echo(f"error: {message}", err=True)
    return typer.Exit(1)


def _split_bind(bind: str) -> tuple[str, int]:
    host, _, port = bind.rpartition(":")
    if not host or not port.isdigit():
        raise typer.BadParameter(f"expected HOST:PORT, got {bind!r}", param_hint="--bind")
    return host.strip("[]"), int(port)


def _saved_bind(data_dir: Path) -> str:
    path = data_dir / "stams.toml"
    if not path.exists():
        return DEFAULT_BIND
    try:
        return load_settings(path).server.bind
    except ConfigError as err:
        raise _fail(str(err)) from err


def _run_server(service: Service, bind: str) -> None:
    host, port = _split_bind(bind)
    if host not in LOOPBACK_HOSTS:
        typer.echo(
            f"Warning: STAMS has no authentication; binding to {host} exposes "
            "control of your station to the network.",
            err=True,
        )
    uvicorn.run(create_app(service), host=host, port=port, log_level="info")


@app.command()
def serve(
    data_dir: DataDirOption = None,
    bind: Annotated[
        str | None, typer.Option(help="HOST:PORT to listen on; defaults to the saved setting.")
    ] = None,
) -> None:
    """Run the STAMS server."""
    directory = data_dir or default_data_dir()
    _run_server(Service(directory), bind or _saved_bind(directory))


def _demo_settings(norad_ids: list[int]) -> Settings:
    both = [Role.UPLINK, Role.DOWNLINK]
    return Settings(
        location=Location(name="Demo site", latitude=39.0, longitude=-98.0, elevation_m=400),
        devices=[
            DeviceConfig(
                name="hf",
                driver="sim",
                roles=both,
                settings={"coverage_mhz": [(1.8, 54)], "full_duplex": False},
            ),
            DeviceConfig(
                name="vhf",
                driver="sim",
                roles=both,
                settings={"coverage_mhz": [(144, 148), (430, 450)]},
            ),
            DeviceConfig(name="rotor", driver="sim", roles=[Role.ROTATOR]),
        ],
        roles=RolesConfig(
            preference={
                Role.UPLINK: ["vhf", "hf"],
                Role.DOWNLINK: ["vhf", "hf"],
                Role.ROTATOR: ["rotor"],
            }
        ),
        sources=[SourceConfig(name=name, enabled=False) for name in DEFAULT_SOURCES],
        satellites=[SatelliteConfig(norad_id=n) for n in norad_ids],
    )


async def _seed_elements(database: Path, csv_text: str) -> list[int]:
    records, _ = parse_omm_csv(csv_text, "demo", datetime.now(UTC))
    db = await open_db(database)
    try:
        await CatalogStore(db).upsert_elements(records)
    finally:
        await db.close()
    return sorted({r.norad_id for r in records})


@app.command()
def demo(
    data_dir: DataDirOption = None,
    bind: Annotated[str, typer.Option(help="HOST:PORT to listen on.")] = DEFAULT_BIND,
) -> None:
    """Run a self-contained demo: simulated radios and rotator, no network access."""
    directory = data_dir or Path(tempfile.mkdtemp(prefix="stams-demo-"))
    directory.mkdir(parents=True, exist_ok=True)
    csv_text = (resources.files("stams") / "demo_elements.csv").read_text(encoding="utf-8")
    norad_ids = asyncio.run(_seed_elements(directory / "stams.db", csv_text))
    save_settings(_demo_settings(norad_ids), directory / "stams.toml")
    typer.echo(f"Demo data directory: {directory}", err=True)
    _run_server(Service(directory), bind)
