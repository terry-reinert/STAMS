"""Settings schema and the ``stams.toml`` round trip."""

import contextlib
import ipaddress
import os
import sys
import tomllib
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal

import tomli_w
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from stams.drivers.radio import FrequencyRange, Mode, Role
from stams.errors import ConfigError


class _StrictModel(BaseModel):
    """Base for settings models: unknown keys are errors, not ignored."""

    model_config = ConfigDict(extra="forbid")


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
    az_offset_deg: float = Field(default=0.0, ge=-180, le=180, allow_inf_nan=False)
    el_offset_deg: float = Field(default=0.0, ge=-180, le=180, allow_inf_nan=False)

    @model_validator(mode="after")
    def _offsets_need_rotator_role(self) -> DeviceConfig:
        if (self.az_offset_deg or self.el_offset_deg) and Role.ROTATOR not in self.roles:
            raise ValueError("offsets apply only to rotators")
        return self


class RolesConfig(_StrictModel):
    """Device names in preference order for each role."""

    preference: dict[Role, list[str]] = Field(default_factory=dict)


MAX_CALIBRATION_HZ = 50_000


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
    cal_down_hz: int | None = Field(default=None, ge=-MAX_CALIBRATION_HZ, le=MAX_CALIBRATION_HZ)
    cal_up_hz: int | None = Field(default=None, ge=-MAX_CALIBRATION_HZ, le=MAX_CALIBRATION_HZ)
    retune_threshold_hz: int | None = Field(default=None, gt=0)

    @field_validator("uplink_high_hz", "downlink_high_hz")
    @classmethod
    def _high_not_below_low(cls, high: int | None, info: ValidationInfo) -> int | None:
        low_field = str(info.field_name).replace("_high_", "_low_")
        low = info.data.get(low_field)
        if high is not None and low is not None and low > high:
            msg = f"{low_field} ({low}) must not exceed {info.field_name} ({high})"
            raise ValueError(msg)
        return high


class SatelliteConfig(_StrictModel):
    """Per-satellite operator settings."""

    norad_id: int
    enabled: bool = True
    priority: int = 0
    min_elevation_deg: float = 10.0
    default_transponder: str | None = None
    transponders: list[TransponderOverride] = Field(default_factory=list)
    cal_down_hz: int = Field(default=0, ge=-MAX_CALIBRATION_HZ, le=MAX_CALIBRATION_HZ)
    cal_up_hz: int = Field(default=0, ge=-MAX_CALIBRATION_HZ, le=MAX_CALIBRATION_HZ)
    device_overrides: dict[Role, str] = Field(default_factory=dict)


class SourceConfig(_StrictModel):
    """A catalog or element-set source."""

    name: str
    enabled: bool = True
    settings: dict[str, Any] = Field(default_factory=dict)


class DecoderConfig(_StrictModel):
    """An external decoder STAMS receives telemetry frames from."""

    name: str
    driver: str
    enabled: bool = True
    settings: dict[str, Any] = Field(default_factory=dict)


class SchedulerConfig(_StrictModel):
    """Pass scheduling behavior."""

    auto: bool = False
    horizon_hours: int = Field(default=48, gt=0, le=168)
    lead_seconds: int = Field(default=120, gt=0)
    park_at_los: bool = True


class DeadbandBand(_StrictModel):
    """A deadband that applies from a minimum elevation upward."""

    min_elevation_deg: float = Field(ge=0, le=90)
    deadband_deg: float = Field(gt=0)


class TrackerConfig(_StrictModel):
    """Rotator tracking behavior."""

    deadband_deg: float = Field(default=2.0, gt=0)
    deadband_bands: list[DeadbandBand] = Field(default_factory=list)
    flip_elevation_deg: float = Field(default=75.0, gt=0, le=90)
    stall_deg: float = Field(default=5.0, gt=0)
    stall_min_motion_deg: float = Field(default=1.0, gt=0)
    stall_seconds: float = Field(default=15.0, gt=0)

    @model_validator(mode="after")
    def _bands_are_distinct(self) -> TrackerConfig:
        elevations = [b.min_elevation_deg for b in self.deadband_bands]
        if len(set(elevations)) != len(elevations):
            raise ValueError("deadband bands must have distinct min_elevation_deg")
        return self


def deadband_for(config: TrackerConfig, elevation_deg: float) -> float:
    """Return the deadband in degrees that applies at an elevation.

    Args:
        config: Tracker settings.
        elevation_deg: Target elevation in degrees.

    Returns:
        The ``deadband_deg`` of the band with the highest ``min_elevation_deg`` at or below
        the elevation, or ``config.deadband_deg`` when no band applies.
    """
    applicable = [b for b in config.deadband_bands if b.min_elevation_deg <= elevation_deg]
    if not applicable:
        return config.deadband_deg
    return max(applicable, key=lambda b: b.min_elevation_deg).deadband_deg


class TuningMode(StrEnum):
    """Which radio links Doppler correction retunes."""

    FULL = "full"
    DOWNLINK_ONLY = "downlink_only"
    UPLINK_ONLY = "uplink_only"
    OFF = "off"

    @property
    def sends_down(self) -> bool:
        """Whether this mode retunes the downlink."""
        return self in {TuningMode.FULL, TuningMode.DOWNLINK_ONLY}

    @property
    def sends_up(self) -> bool:
        """Whether this mode retunes the uplink."""
        return self in {TuningMode.FULL, TuningMode.UPLINK_ONLY}


class MasterDial(StrEnum):
    """Which link an operator's dial turn drives."""

    DOWNLINK = "downlink"
    UPLINK = "uplink"
    BOTH = "both"


class RetuneThresholds(_StrictModel):
    """Largest frequency error in hertz left uncorrected, per mode group; more retunes."""

    ssb_hz: int = Field(default=50, gt=0)
    cw_hz: int = Field(default=50, gt=0)
    fm_hz: int = Field(default=500, gt=0)
    digital_hz: int = Field(default=20, gt=0)

    def for_mode(self, mode: Mode) -> int:
        """Return the threshold for the group a mode belongs to."""
        match mode:
            case Mode.LSB | Mode.USB:
                return self.ssb_hz
            case Mode.CW | Mode.CWR:
                return self.cw_hz
            case Mode.FM | Mode.AM:
                return self.fm_hz
            case Mode.DATA:
                return self.digital_hz


class DopplerConfig(_StrictModel):
    """Doppler correction behavior while a pass is tracked."""

    tuning: TuningMode = TuningMode.FULL
    master_dial: MasterDial = MasterDial.DOWNLINK
    intent_threshold_hz: int = Field(default=20, gt=0)
    retune: RetuneThresholds = Field(default_factory=RetuneThresholds)
    radio_retry_seconds: float = Field(default=10.0, gt=0)


def _bare_host(value: str) -> str:
    """Accept a hostname or IP literal; refuse a scheme, port, path, or wildcard."""
    name = value.strip("[]")
    with contextlib.suppress(ValueError):
        ipaddress.ip_address(name)
        return value
    labels = name.rstrip(".").split(".")
    if not all(label and label.replace("-", "").isalnum() for label in labels):
        msg = f"{value!r} is not a bare hostname or IP address; no scheme, port, or wildcard"
        raise ValueError(msg)
    return value


class ServerConfig(_StrictModel):
    """HTTP server settings."""

    bind: str = "127.0.0.1:8730"
    allowed_hosts: list[Annotated[str, AfterValidator(_bare_host)]] = Field(default_factory=list)


class PttPolicy(StrEnum):
    """When the station may key a transmitter."""

    NEVER = "never"
    MANUAL = "manual"
    AUTO = "auto"


class Settings(_StrictModel):
    """Complete contents of ``stams.toml``."""

    location: Location | None = None
    devices: list[DeviceConfig] = Field(default_factory=list)
    roles: RolesConfig = Field(default_factory=RolesConfig)
    satellites: list[SatelliteConfig] = Field(default_factory=list)
    sources: list[SourceConfig] = Field(default_factory=list)
    decoders: list[DecoderConfig] = Field(default_factory=list)
    scheduler: SchedulerConfig = Field(default_factory=SchedulerConfig)
    tracker: TrackerConfig = Field(default_factory=TrackerConfig)
    doppler: DopplerConfig = Field(default_factory=DopplerConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)
    ptt_policy: PttPolicy = PttPolicy.NEVER
    tick_rate_hz: float = Field(default=1.0, gt=0, le=5)


DEFAULT_SOURCES = ("celestrak", "satnogs_tle", "satnogs_transmitters", "amsat", "je9pel")


def default_data_dir() -> Path:
    """Return the platform's per-user data directory for STAMS."""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "stams"
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "stams"


def default_settings() -> Settings:
    """Return settings for a fresh install: every default source and no location."""
    return Settings(sources=[SourceConfig(name=name) for name in DEFAULT_SOURCES])


def load_settings(path: Path) -> Settings:
    """Read and validate a settings file without modifying it.

    Args:
        path: Location of ``stams.toml``.

    Returns:
        The validated settings.

    Raises:
        ConfigError: The file cannot be read, is not UTF-8, is not valid TOML, or fails
            validation. A read or decode failure names the file path as the field.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise ConfigError.of(str(path), f"cannot read settings: {err}") from err
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as err:
        raise ConfigError.of("<toml>", f"{path}: {err}") from err
    try:
        return Settings.model_validate(raw)
    except ValidationError as err:
        raise ConfigError.from_validation(err) from err


def save_settings(settings: Settings, path: Path) -> bytes:
    """Write settings atomically: a temporary file is flushed to disk, then renamed.

    If any step fails the temporary file is removed, ``path`` is left as it was, and
    the original error is raised.

    Args:
        settings: Settings to persist.
        path: Destination ``stams.toml``.

    Returns:
        The exact bytes written to ``path``.
    """
    data = tomli_w.dumps(settings.model_dump(mode="json", exclude_none=True)).encode()
    temp = path.with_suffix(".tmp")
    try:
        with temp.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            temp.unlink(missing_ok=True)
        raise
    return data


def driver_registry_for(
    device: DeviceConfig, radios: Mapping[str, type], rotators: Mapping[str, type]
) -> Mapping[str, type]:
    """Return the registry a device's driver is looked up in, chosen by its roles.

    A device with the rotator role is a rotator; any other device, including one with
    no roles yet, is a radio.

    Raises:
        ConfigError: The device has the rotator role together with an uplink or downlink role.
    """
    if Role.ROTATOR not in device.roles:
        return radios
    if Role.UPLINK in device.roles or Role.DOWNLINK in device.roles:
        raise ConfigError.of(
            "roles",
            f"device {device.name!r} cannot be both a rotator and a radio; "
            f"got roles {[str(r) for r in device.roles]}",
        )
    return rotators


def _validate_references(settings: Settings) -> None:
    roles = {device.name: device.roles for device in settings.devices}
    names = set(roles)
    for role, preferred in settings.roles.preference.items():
        for position, name in enumerate(preferred):
            if name not in names:
                raise ConfigError.of(
                    f"roles.preference.{role.value}[{position}]",
                    f"unknown device {name!r}; configured: {sorted(names)}",
                )
    for index, satellite in enumerate(settings.satellites):
        for role, name in satellite.device_overrides.items():
            field = f"satellites[{index}].device_overrides.{role.value}"
            if name not in names:
                raise ConfigError.of(field, f"unknown device {name!r}; configured: {sorted(names)}")
            if role not in roles[name]:
                raise ConfigError.of(
                    field, f"override for {role.value} names {name}, which lacks that role"
                )


def validate_drivers(
    settings: Settings, radios: Mapping[str, type], rotators: Mapping[str, type]
) -> None:
    """Check devices and every setting that refers to a device by name.

    Device names must be unique, roles consistent, and each driver known. A device
    with the rotator role is looked up in ``rotators``; every other device in
    ``radios``. Every name in ``roles.preference`` and every value in a satellite's
    ``device_overrides`` must name a configured device, and an override must name a
    device that holds the overridden role.

    Args:
        settings: Settings whose devices and device references are checked.
        radios: Known radio driver classes by name.
        rotators: Known rotator driver classes by name.

    Raises:
        ConfigError: A device name repeats, a device is both rotator and radio, a
            driver is missing from the registry that applies to the device, a
            preference or override names a device that is not configured, or an
            override names a device without the overridden role.
    """
    seen: set[str] = set()
    for index, device in enumerate(settings.devices):
        if device.name in seen:
            raise ConfigError.of(f"devices[{index}].name", f"duplicate device name {device.name!r}")
        seen.add(device.name)
        try:
            registry = driver_registry_for(device, radios, rotators)
        except ConfigError as err:
            raise ConfigError.of(f"devices[{index}].roles", err.message) from err
        if device.driver not in registry:
            kind = "rotator" if registry is rotators else "radio"
            raise ConfigError.of(
                f"devices[{index}].driver",
                f"unknown {kind} driver {device.driver!r} for device {device.name!r}; "
                f"known: {sorted(registry)}",
            )
    _validate_references(settings)


def validate_decoders(settings: Settings, sources: Mapping[str, type]) -> None:
    """Check decoder names and drivers.

    Each decoder's own ``settings`` are validated where its supervisor is built.

    Args:
        settings: Settings whose decoders are checked.
        sources: Known telemetry source classes by driver name.

    Raises:
        ConfigError: A decoder name repeats, or a driver is not in ``sources``.
    """
    seen: set[str] = set()
    for index, decoder in enumerate(settings.decoders):
        if decoder.name in seen:
            raise ConfigError.of(
                f"decoders[{index}].name", f"duplicate decoder name {decoder.name!r}"
            )
        seen.add(decoder.name)
        if decoder.driver not in sources:
            raise ConfigError.of(
                f"decoders[{index}].driver",
                f"unknown telemetry driver {decoder.driver!r} for decoder {decoder.name!r}; "
                f"known: {sorted(sources)}",
            )
