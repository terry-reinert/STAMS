"""Settings schema and the ``stams.toml`` round trip."""

import os
import sys
import tomllib
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

import tomli_w
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from stams.drivers.radio import FrequencyRange, Role


class _StrictModel(BaseModel):
    """Base for settings models: unknown keys are errors, not ignored."""

    model_config = ConfigDict(extra="forbid")


class ConfigError(Exception):
    """Settings could not be loaded.

    Attributes:
        field: Dotted path of the offending setting, or ``<toml>`` for syntax errors.
        message: Human-readable explanation.
    """

    def __init__(self, field: str, message: str) -> None:
        """Create the error.

        Args:
            field: Dotted path of the offending setting.
            message: Human-readable explanation.
        """
        super().__init__(f"{field}: {message}")
        self.field = field
        self.message = message


class Location(_StrictModel):
    """Ground station position."""

    name: str
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    elevation_m: float


class DeviceConfig(_StrictModel):
    """A radio or rotator and the driver that controls it."""

    name: str
    driver: str
    settings: dict[str, Any] = Field(default_factory=dict)
    roles: list[Role] = Field(default_factory=list)
    coverage: dict[Role, list[FrequencyRange]] | None = None


class RolesConfig(_StrictModel):
    """Device names in preference order for each role."""

    preference: dict[Role, list[str]] = Field(default_factory=dict)


class TransponderOverride(_StrictModel):
    """Operator changes to one transponder, keyed by its UUID."""

    uuid: str
    description: str | None = None
    uplink_low_hz: int | None = None
    uplink_high_hz: int | None = None
    downlink_low_hz: int | None = None
    downlink_high_hz: int | None = None
    uplink_mode: str | None = None
    downlink_mode: str | None = None
    inverting: bool | None = None
    baud: float | None = None
    subtone_hz: float | None = None
    callsign: str | None = None
    status: Literal["active", "inactive", "invalid"] | None = None


class SatelliteConfig(_StrictModel):
    """Per-satellite operator settings."""

    norad_id: int
    enabled: bool = True
    priority: int = 0
    min_elevation_deg: float = 10.0
    default_transponder: str | None = None
    transponders: list[TransponderOverride] = Field(default_factory=list)
    cal_down_hz: int = 0
    cal_up_hz: int = 0
    device_overrides: dict[Role, str] = Field(default_factory=dict)


class SourceConfig(_StrictModel):
    """A catalog or element-set source."""

    name: str
    enabled: bool = True
    settings: dict[str, Any] = Field(default_factory=dict)


class SchedulerConfig(_StrictModel):
    """Pass scheduling behavior."""

    auto: bool = False
    horizon_hours: int = 48
    lead_seconds: int = 120
    park_at_los: bool = True


class ServerConfig(_StrictModel):
    """HTTP server settings."""

    bind: str = "127.0.0.1:8730"


class PttPolicy(StrEnum):
    """When the station may key a transmitter."""

    NEVER = "never"
    MANUAL = "manual"
    AUTO = "auto"


class Settings(_StrictModel):
    """Complete contents of ``stams.toml``."""

    location: Location
    devices: list[DeviceConfig] = Field(default_factory=list)
    roles: RolesConfig = Field(default_factory=RolesConfig)
    satellites: list[SatelliteConfig] = Field(default_factory=list)
    sources: list[SourceConfig] = Field(default_factory=list)
    scheduler: SchedulerConfig = Field(default_factory=SchedulerConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)
    ptt_policy: PttPolicy = PttPolicy.NEVER
    tick_rate_hz: float = Field(default=1.0, gt=0)


DEFAULT_SOURCES = ("celestrak", "satnogs_tle", "satnogs_transmitters", "amsat", "je9pel")


def default_data_dir() -> Path:
    """Return the platform's per-user data directory for STAMS."""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "stams"
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "stams"


def default_settings() -> Settings:
    """Return settings for a fresh install with an unset location."""
    return Settings(
        location=Location(name="Unset", latitude=0.0, longitude=0.0, elevation_m=0.0),
        sources=[SourceConfig(name=name) for name in DEFAULT_SOURCES],
    )


def load_settings(path: Path) -> Settings:
    """Read and validate a settings file without modifying it.

    Args:
        path: Location of ``stams.toml``.

    Returns:
        The validated settings.

    Raises:
        ConfigError: The file is not valid TOML or fails validation.
    """
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as err:
        raise ConfigError("<toml>", f"{path}: {err}") from err
    try:
        return Settings.model_validate(raw)
    except ValidationError as err:
        first = err.errors()[0]
        field = ".".join(str(part) for part in first["loc"])
        raise ConfigError(field, first["msg"]) from err


def save_settings(settings: Settings, path: Path) -> None:
    """Write settings atomically via a temporary file and rename.

    Args:
        settings: Settings to persist.
        path: Destination ``stams.toml``.
    """
    data = settings.model_dump(mode="json", exclude_none=True)
    temp = path.with_suffix(".tmp")
    with temp.open("wb") as handle:
        tomli_w.dump(data, handle)
    os.replace(temp, path)


def validate_drivers(settings: Settings, registry: Mapping[str, type]) -> None:
    """Check that device names are unique and each names a known driver.

    Args:
        settings: Settings whose devices are checked.
        registry: Known driver classes by name.

    Raises:
        ConfigError: A device name repeats or a driver is missing from ``registry``.
    """
    seen: set[str] = set()
    for index, device in enumerate(settings.devices):
        if device.name in seen:
            raise ConfigError(f"devices[{index}].name", f"duplicate device name {device.name!r}")
        seen.add(device.name)
        if device.driver not in registry:
            raise ConfigError(
                f"devices[{index}].driver",
                f"unknown driver {device.driver!r} for device {device.name!r}; "
                f"known: {sorted(registry)}",
            )
