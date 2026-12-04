"""Server startup for ``stams serve`` and ``stams demo``."""

import ipaddress
import json
import logging
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

import typer
import uvicorn
from uvicorn.logging import DefaultFormatter

from stams.api import app as api_app
from stams.api.app import create_app
from stams.api.origin import WILDCARD_HOSTS
from stams.catalog.models import Transponder
from stams.catalog.omm import parse_omm_csv
from stams.catalog.store import CatalogStore
from stams.config import (
    DEFAULT_SOURCES,
    DecoderConfig,
    DeviceConfig,
    Location,
    RolesConfig,
    SatelliteConfig,
    Settings,
    SourceConfig,
    load_settings,
)
from stams.db import open_db
from stams.drivers.radio import Role
from stams.errors import ConfigError
from stams.service import Service, prepare_settings

DEFAULT_BIND = "127.0.0.1:8730"
MAX_PORT = 65535
LOG_HANDLER = "stams-cli"


def fail(message: str) -> typer.Exit:
    """Print ``error: <message>`` to stderr and return an exit with status 1 to raise."""
    typer.echo(f"error: {message}", err=True)
    return typer.Exit(1)


def split_bind(bind: str) -> tuple[str, int]:
    """Split ``HOST:PORT``; an IPv6 host must be bracketed, as in ``[::1]:8730``."""
    host, _, port = bind.rpartition(":")
    if not host or not port.isdigit():
        raise typer.BadParameter(f"expected HOST:PORT, got {bind!r}", param_hint="--bind")
    if ":" in host and not host.startswith("["):
        raise typer.BadParameter(
            f"IPv6 hosts need brackets, as in [::1]:8730; got {bind!r}", param_hint="--bind"
        )
    if not 1 <= int(port) <= MAX_PORT:
        raise typer.BadParameter(f"port must be 1-{MAX_PORT}, got {port}", param_hint="--bind")
    return host.strip("[]"), int(port)


def is_loopback(host: str) -> bool:
    """Return True for ``localhost`` and any loopback IP address."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_settings(data_dir: Path) -> str:
    """Validate ``stams.toml`` as the server will at start and return its bind address.

    Builds the station and the sources without connecting or fetching anything, so an
    unknown driver or source, invalid device settings, or a dangling device reference
    is reported before the server starts.

    Returns:
        The saved bind address, or the default when there is no settings file.

    Raises:
        typer.Exit: The settings are invalid; ``error: <field>: <message>`` was printed.
    """
    path = data_dir / "stams.toml"
    if not path.exists():
        return DEFAULT_BIND
    try:
        settings = load_settings(path)
        prepare_settings(settings, lambda: datetime.now(UTC))
    except ConfigError as err:
        raise fail(str(err)) from err
    return settings.server.bind


def configure_logging() -> None:
    """Send ``stams`` log records at INFO and above to stderr, formatted like uvicorn's.

    Calling it again adds no second handler.
    """
    logger = logging.getLogger("stams")
    logger.setLevel(logging.INFO)
    if any(h.name == LOG_HANDLER for h in logger.handlers):
        return
    handler = logging.StreamHandler()
    handler.name = LOG_HANDLER
    handler.setFormatter(DefaultFormatter("%(levelprefix)s %(message)s"))
    logger.addHandler(handler)


def _saved_allowed_hosts(service: Service) -> list[str]:
    path = service.settings_path
    return load_settings(path).server.allowed_hosts if path.exists() else []


def run_server(service: Service, bind: str) -> None:
    """Serve ``service`` over HTTP, warning when the bind address is not loopback."""
    configure_logging()
    host, port = split_bind(bind)
    if not is_loopback(host):
        typer.echo(
            f"Warning: STAMS has no authentication; binding to {host} exposes "
            "control of your station to the network.",
            err=True,
        )
    if host in WILDCARD_HOSTS and not _saved_allowed_hosts(service):
        typer.echo(
            "Warning: with a wildcard bind and no server.allowed_hosts, the station accepts "
            "any Host header and is exposed to DNS rebinding.",
            err=True,
        )
    wildcard = host in WILDCARD_HOSTS
    shown = f"{'localhost' if wildcard else host}:{port}"
    suffix = " (all interfaces)" if wildcard else ""
    if api_app.web_built():
        typer.echo(f"Web UI: http://{shown}/{suffix}", err=True)
    else:
        typer.echo(f"Web UI: not built; API docs at http://{shown}/api/docs{suffix}", err=True)
    uvicorn.run(create_app(service, host), host=host, port=port, log_level="info")


def demo_settings(norad_ids: list[int]) -> Settings:
    """Return demo settings: simulated devices, no network sources, the given satellites on."""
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
        decoders=[DecoderConfig(name="decoder", driver="sim")],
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


async def seed_demo_data(database: Path) -> list[int]:
    """Store the bundled demo element sets and transponders in ``database``.

    Returns:
        The catalog numbers of the seeded element sets, sorted.
    """
    package = resources.files("stams")
    csv_text = (package / "demo_elements.csv").read_text(encoding="utf-8")
    transponders = [
        Transponder.model_validate(item)
        for item in json.loads((package / "demo_transponders.json").read_text(encoding="utf-8"))
    ]
    records, _ = parse_omm_csv(csv_text, "demo", datetime.now(UTC))
    db = await open_db(database)
    try:
        store = CatalogStore(db)
        await store.upsert_elements(records, source="demo")
        await store.upsert_transponders(transponders, source="demo")
    finally:
        await db.close()
    return sorted({r.norad_id for r in records})
