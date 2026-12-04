"""Tests for settings models and the stams.toml round trip."""

import os
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from stams.config import (
    DeadbandBand,
    DecoderConfig,
    DeviceConfig,
    DopplerConfig,
    MasterDial,
    PttPolicy,
    SatelliteConfig,
    Settings,
    TrackerConfig,
    TransponderOverride,
    TuningMode,
    deadband_for,
    default_data_dir,
    default_settings,
    load_settings,
    save_settings,
    validate_decoders,
)
from stams.drivers.radio import FrequencyRange, Mode, Role
from stams.errors import ConfigError

FIXTURE = Path(__file__).parent / "fixtures" / "stams.toml"


def test_round_trip_preserves_all_fields(tmp_path: Path) -> None:
    original = load_settings(FIXTURE)
    target = tmp_path / "stams.toml"
    written = save_settings(original, target)
    assert written == target.read_bytes()
    assert load_settings(target) == original
    assert not target.with_suffix(".tmp").exists()


def test_fixture_exercises_nested_sections() -> None:
    settings = load_settings(FIXTURE)
    assert [d.name for d in settings.devices] == ["ic9100", "sdrpp", "g5500"]
    assert settings.satellites[0].transponders[0].uuid == "iss-fm"
    assert settings.satellites[0].device_overrides
    assert settings.devices[0].coverage is not None


def test_invalid_latitude_names_field(tmp_path: Path) -> None:
    path = tmp_path / "stams.toml"
    path.write_text(
        FIXTURE.read_text().replace("latitude = 35.2271", "latitude = 95"),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError) as excinfo:
        load_settings(path)
    assert excinfo.value.field == "location.latitude"
    assert str(excinfo.value).startswith("location.latitude: ")


def test_bad_toml_does_not_rewrite(tmp_path: Path) -> None:
    path = tmp_path / "stams.toml"
    garbage = b"this is [not toml =\n"
    path.write_bytes(garbage)
    with pytest.raises(ConfigError) as excinfo:
        load_settings(path)
    assert excinfo.value.field == "<toml>"
    assert path.read_bytes() == garbage


def test_default_settings_has_ptt_never() -> None:
    settings = default_settings()
    assert settings.ptt_policy is PttPolicy.NEVER
    assert settings.location is None
    assert [s.name for s in settings.sources] == [
        "celestrak",
        "satnogs_tle",
        "satnogs_transmitters",
        "amsat",
        "je9pel",
    ]
    assert all(s.enabled for s in settings.sources)


def test_default_settings_round_trip(tmp_path: Path) -> None:
    target = tmp_path / "stams.toml"
    save_settings(default_settings(), target)
    assert load_settings(target) == default_settings()


def test_frequency_range_rejects_inverted() -> None:
    with pytest.raises(ValidationError):
        FrequencyRange(low_hz=146_000_000, high_hz=144_000_000)
    with pytest.raises(ValidationError):
        FrequencyRange(low_hz=144_000_000, high_hz=144_000_000)


def test_default_data_dir_linux_uses_xdg(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setenv("XDG_DATA_HOME", "/xdg")
    assert default_data_dir() == Path("/xdg/stams")


def test_default_data_dir_linux_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    assert default_data_dir() == Path.home() / ".local" / "share" / "stams"


def test_default_data_dir_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.platform", "darwin")
    expected = Path.home() / "Library" / "Application Support" / "stams"
    assert default_data_dir() == expected


def test_settings_rejects_unknown_key(tmp_path: Path) -> None:
    path = tmp_path / "stams.toml"
    path.write_text(FIXTURE.read_text() + "\n[scheduler_typo]\nauto = true\n", encoding="utf-8")
    with pytest.raises(ConfigError) as excinfo:
        load_settings(path)
    assert excinfo.value.field == "scheduler_typo"


def test_nested_model_rejects_unknown_key(tmp_path: Path) -> None:
    path = tmp_path / "stams.toml"
    path.write_text(
        FIXTURE.read_text().replace('name = "Home"', 'name = "Home"\nlatitud = 1.0'),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError) as excinfo:
        load_settings(path)
    assert excinfo.value.field == "location.latitud"


@pytest.mark.parametrize("rate", [0.0, -1.0])
def test_tick_rate_must_be_positive(rate: float) -> None:
    data = default_settings().model_dump(mode="json")
    data["tick_rate_hz"] = rate
    with pytest.raises(ValidationError):
        Settings.model_validate(data)


def test_load_settings_reports_every_invalid_field(tmp_path: Path) -> None:
    path = tmp_path / "stams.toml"
    text = FIXTURE.read_text().replace("latitude = 35.2271", "latitude = 95")
    path.write_text(text.replace("longitude = ", "longitude = 999 #", 1), encoding="utf-8")
    with pytest.raises(ConfigError) as excinfo:
        load_settings(path)
    assert [e.field for e in excinfo.value.errors] == ["location.latitude", "location.longitude"]
    assert excinfo.value.field == "location.latitude"


def test_default_settings_write_no_location_table(tmp_path: Path) -> None:
    target = tmp_path / "stams.toml"
    save_settings(default_settings(), target)
    assert "[location]" not in target.read_text()
    assert load_settings(target).location is None


def test_missing_file_is_a_config_error_naming_the_path(tmp_path: Path) -> None:
    path = tmp_path / "absent.toml"
    with pytest.raises(ConfigError) as excinfo:
        load_settings(path)
    assert excinfo.value.field == str(path)


def test_unreadable_file_is_a_config_error_naming_the_path(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as excinfo:
        load_settings(tmp_path)
    assert excinfo.value.field == str(tmp_path)


def test_non_utf8_file_is_a_config_error_naming_the_path(tmp_path: Path) -> None:
    path = tmp_path / "stams.toml"
    path.write_bytes(b'ptt_policy = "\xff"\n')
    with pytest.raises(ConfigError) as excinfo:
        load_settings(path)
    assert excinfo.value.field == str(path)
    assert "utf-8" in excinfo.value.message


def test_save_settings_fsyncs_before_replacing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "stams.toml"
    calls: list[str] = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd: int) -> None:
        calls.append("fsync")
        real_fsync(fd)

    def replace(src: Any, dst: Any) -> None:
        calls.append("replace")
        real_replace(src, dst)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)
    save_settings(default_settings(), target)
    assert calls[:2] == ["fsync", "replace"]
    assert load_settings(target) == default_settings()


def test_save_settings_keeps_the_original_error_when_cleanup_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken_replace(*args: Any) -> None:
        raise OSError("disk full")

    def broken_unlink(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError("read-only directory")

    monkeypatch.setattr(os, "replace", broken_replace)
    monkeypatch.setattr(Path, "unlink", broken_unlink)
    with pytest.raises(OSError, match="disk full"):
        save_settings(default_settings(), tmp_path / "stams.toml")


@pytest.mark.parametrize("failing", ["fsync", "replace"])
def test_save_settings_removes_temp_file_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    target = tmp_path / "stams.toml"
    target.write_bytes(b"# original\n")

    def broken(*args: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, failing, broken)
    with pytest.raises(OSError, match="disk full"):
        save_settings(default_settings(), target)
    assert target.read_bytes() == b"# original\n"
    assert list(tmp_path.iterdir()) == [target]


def _with_transponder(**override: int) -> dict[str, Any]:
    data = default_settings().model_dump(mode="json")
    data["satellites"] = [{"norad_id": 1, "transponders": [{"uuid": "t", **override}]}]
    return data


@pytest.mark.parametrize("link", ["uplink", "downlink"])
def test_transponder_override_rejects_inverted_edges_naming_the_high_edge(link: str) -> None:
    data = _with_transponder(**{f"{link}_low_hz": 145_000_000, f"{link}_high_hz": 144_000_000})
    with pytest.raises(ValidationError) as excinfo:
        Settings.model_validate(data)
    error = ConfigError.from_validation(excinfo.value)
    assert error.field == f"satellites[0].transponders[0].{link}_high_hz"
    assert "must not exceed" in error.message


@pytest.mark.parametrize(
    "override",
    [
        {"uplink_low_hz": 145_000_000, "uplink_high_hz": 145_100_000},
        {"uplink_low_hz": 145_000_000, "uplink_high_hz": 145_000_000},
        {"downlink_low_hz": 145_800_000, "downlink_high_hz": 145_800_000},
        {"downlink_low_hz": 145_800_000},
        {"downlink_high_hz": 145_800_000},
    ],
)
def test_transponder_override_accepts_ordered_or_equal_edges(
    override: dict[str, int],
) -> None:
    Settings.model_validate(_with_transponder(**override))


@pytest.mark.parametrize(
    ("key", "value"),
    [("horizon_hours", 0), ("horizon_hours", -1), ("horizon_hours", 169), ("lead_seconds", 0)],
)
def test_scheduler_bounds(key: str, value: int) -> None:
    data = default_settings().model_dump(mode="json")
    data["scheduler"] = {key: value}
    with pytest.raises(ValidationError) as excinfo:
        Settings.model_validate(data)
    assert key in str(excinfo.value)


def test_scheduler_accepts_a_week_horizon() -> None:
    data = default_settings().model_dump(mode="json")
    data["scheduler"] = {"horizon_hours": 168, "lead_seconds": 1}
    assert Settings.model_validate(data).scheduler.horizon_hours == 168


def test_deadband_for_picks_highest_band_at_or_below_elevation() -> None:
    cfg = TrackerConfig(
        deadband_bands=[
            DeadbandBand(min_elevation_deg=60, deadband_deg=1.0),
            DeadbandBand(min_elevation_deg=30, deadband_deg=1.5),
        ]
    )
    assert deadband_for(cfg, 10) == 2.0
    assert deadband_for(cfg, 45) == 1.5
    assert deadband_for(cfg, 60) == 1.0


def test_deadband_for_without_bands_uses_the_default() -> None:
    assert deadband_for(TrackerConfig(deadband_deg=3.0), 80) == 3.0


def test_radio_offset_is_rejected() -> None:
    with pytest.raises(ValidationError, match="offsets apply only to rotators"):
        DeviceConfig(name="r", driver="sim", roles=[Role.DOWNLINK], az_offset_deg=1.0)


def test_rotator_offsets_are_accepted() -> None:
    device = DeviceConfig(
        name="g", driver="sim", roles=[Role.ROTATOR], az_offset_deg=2.5, el_offset_deg=-1.0
    )
    assert (device.az_offset_deg, device.el_offset_deg) == (2.5, -1.0)


def test_zero_offsets_are_accepted_on_a_radio() -> None:
    device = DeviceConfig(name="r", driver="sim", roles=[Role.DOWNLINK])
    assert (device.az_offset_deg, device.el_offset_deg) == (0.0, 0.0)


def test_rotator_offsets_and_tracker_round_trip_through_toml(tmp_path: Path) -> None:
    settings = Settings(
        devices=[
            DeviceConfig(
                name="g", driver="sim", roles=[Role.ROTATOR], az_offset_deg=2.5, el_offset_deg=-1.0
            )
        ],
        tracker=TrackerConfig(
            deadband_bands=[DeadbandBand(min_elevation_deg=30, deadband_deg=1.5)],
            flip_elevation_deg=80.0,
        ),
    )
    path = tmp_path / "stams.toml"
    save_settings(settings, path)
    loaded = load_settings(path)
    assert loaded == settings
    assert loaded.devices[0].az_offset_deg == 2.5
    assert loaded.devices[0].el_offset_deg == -1.0


@pytest.mark.parametrize("rate", [5.1, 10.0])
def test_tick_rate_above_five_is_rejected(rate: float) -> None:
    data = default_settings().model_dump(mode="json")
    data["tick_rate_hz"] = rate
    with pytest.raises(ValidationError):
        Settings.model_validate(data)


def test_tick_rate_of_five_is_accepted() -> None:
    data = default_settings().model_dump(mode="json")
    data["tick_rate_hz"] = 5.0
    assert Settings.model_validate(data).tick_rate_hz == 5.0


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("deadband_deg", 0),
        ("flip_elevation_deg", 0),
        ("flip_elevation_deg", 91),
        ("stall_deg", 0),
        ("stall_min_motion_deg", 0),
        ("stall_seconds", 0),
    ],
)
def test_tracker_bounds(key: str, value: float) -> None:
    with pytest.raises(ValidationError):
        TrackerConfig.model_validate({key: value})


@pytest.mark.parametrize("band", [(-1, 1.0), (91, 1.0), (30, 0)])
def test_deadband_band_bounds(band: tuple[float, float]) -> None:
    with pytest.raises(ValidationError):
        DeadbandBand(min_elevation_deg=band[0], deadband_deg=band[1])


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("az_offset_deg", float("nan")),
        ("el_offset_deg", float("inf")),
        ("el_offset_deg", 200.0),
        ("az_offset_deg", -180.5),
    ],
)
def test_rotator_offsets_must_be_finite_and_within_180(key: str, value: float) -> None:
    with pytest.raises(ValidationError):
        DeviceConfig.model_validate(
            {"name": "g", "driver": "sim", "roles": [Role.ROTATOR], key: value}
        )


def test_duplicate_deadband_band_elevations_are_rejected() -> None:
    with pytest.raises(ValidationError, match="deadband bands must have distinct"):
        TrackerConfig(
            deadband_bands=[
                DeadbandBand(min_elevation_deg=30, deadband_deg=1.0),
                DeadbandBand(min_elevation_deg=30, deadband_deg=1.5),
            ]
        )


def test_doppler_defaults() -> None:
    cfg = DopplerConfig()
    assert (cfg.tuning, cfg.master_dial, cfg.intent_threshold_hz) == (
        TuningMode.FULL,
        MasterDial.DOWNLINK,
        20,
    )
    assert cfg.radio_retry_seconds == 10.0
    modes = (Mode.LSB, Mode.USB, Mode.CW, Mode.CWR, Mode.FM, Mode.AM, Mode.DATA)
    assert [cfg.retune.for_mode(m) for m in modes] == [50, 50, 50, 50, 500, 500, 20]
    assert Settings().doppler == cfg


@pytest.mark.parametrize(
    ("mode", "down", "up"),
    [
        (TuningMode.FULL, True, True),
        (TuningMode.DOWNLINK_ONLY, True, False),
        (TuningMode.UPLINK_ONLY, False, True),
        (TuningMode.OFF, False, False),
    ],
)
def test_tuning_mode_names_the_links_it_sends(mode: TuningMode, down: bool, up: bool) -> None:
    assert (mode.sends_down, mode.sends_up) == (down, up)


def test_transponder_override_calibration_round_trips_through_toml(tmp_path: Path) -> None:
    override = TransponderOverride(
        uuid="abc", cal_down_hz=-150, cal_up_hz=200, retune_threshold_hz=30
    )
    settings = Settings(satellites=[SatelliteConfig(norad_id=25544, transponders=[override])])
    target = tmp_path / "stams.toml"
    save_settings(settings, target)
    loaded = load_settings(target).satellites[0].transponders[0]
    assert (loaded.cal_down_hz, loaded.cal_up_hz, loaded.retune_threshold_hz) == (-150, 200, 30)


def test_doppler_section_round_trips_through_toml(tmp_path: Path) -> None:
    settings = Settings(doppler=DopplerConfig(tuning=TuningMode.OFF, master_dial="both"))
    target = tmp_path / "stams.toml"
    save_settings(settings, target)
    assert load_settings(target).doppler == settings.doppler


@pytest.mark.parametrize("value", [0, -5])
def test_retune_threshold_must_be_positive(value: int) -> None:
    with pytest.raises(ValidationError):
        TransponderOverride(uuid="x", retune_threshold_hz=value)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"intent_threshold_hz": 0},
        {"radio_retry_seconds": 0},
        {"retune": {"ssb_hz": 0}},
        {"tuning": "sideways"},
        {"master_dial": "neither"},
    ],
)
def test_doppler_rejects_bad_values(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        DopplerConfig(**kwargs)


@pytest.mark.parametrize("field", ["cal_down_hz", "cal_up_hz"])
@pytest.mark.parametrize("value", [50_001, -50_001])
def test_calibration_offsets_are_bounded_to_50_khz(field: str, value: int) -> None:
    with pytest.raises(ValidationError, match=field):
        SatelliteConfig.model_validate({"norad_id": 1, field: value})
    with pytest.raises(ValidationError, match=field):
        TransponderOverride.model_validate({"uuid": "x", field: value})


@pytest.mark.parametrize("value", [50_000, -50_000])
def test_calibration_offsets_at_50_khz_are_accepted(value: int) -> None:
    satellite = SatelliteConfig(norad_id=1, cal_down_hz=value, cal_up_hz=value)
    override = TransponderOverride(uuid="x", cal_down_hz=value, cal_up_hz=value)
    assert (satellite.cal_down_hz, override.cal_up_hz) == (value, value)


@pytest.mark.parametrize(
    "entry", ["http://station", "station:8730", "*", "*.lan", "", "st ation", "station/x"]
)
def test_allowed_hosts_rejects_non_hostnames_naming_the_entry(entry: str) -> None:
    with pytest.raises(ValidationError) as excinfo:
        Settings.model_validate({"server": {"allowed_hosts": ["station.lan", entry]}})
    assert ConfigError.from_validation(excinfo.value).field == "server.allowed_hosts[1]"


@pytest.mark.parametrize("entry", ["station", "Station.LAN", "station.lan.", "192.168.1.5", "::1"])
def test_allowed_hosts_accepts_hostnames_and_addresses(entry: str) -> None:
    assert Settings.model_validate({"server": {"allowed_hosts": [entry]}})


DECODERS_TOML = """
[[decoders]]
name = "gr-satellites"
driver = "kiss_tcp"

[decoders.settings]
port = 8001
"""


def test_decoders_round_trip_through_toml(tmp_path: Path) -> None:
    path = tmp_path / "stams.toml"
    path.write_text(DECODERS_TOML, encoding="utf-8")
    loaded = load_settings(path)
    assert loaded.decoders == [
        DecoderConfig(name="gr-satellites", driver="kiss_tcp", settings={"port": 8001})
    ]
    target = tmp_path / "saved.toml"
    save_settings(loaded, target)
    assert load_settings(target) == loaded


def test_decoders_default_to_none() -> None:
    assert default_settings().decoders == []


def test_validate_decoders_rejects_duplicate_names() -> None:
    settings = Settings(
        decoders=[
            DecoderConfig(name="a", driver="sim"),
            DecoderConfig(name="a", driver="sim"),
        ]
    )
    with pytest.raises(ConfigError) as excinfo:
        validate_decoders(settings, {"sim": object})
    assert excinfo.value.field == "decoders[1].name"


def test_validate_decoders_rejects_unknown_driver() -> None:
    settings = Settings(decoders=[DecoderConfig(name="a", driver="nope")])
    with pytest.raises(ConfigError) as excinfo:
        validate_decoders(settings, {"kiss_tcp": object, "sim": object})
    assert excinfo.value.field == "decoders[0].driver"
    assert "kiss_tcp" in excinfo.value.message
    assert "sim" in excinfo.value.message


def test_validate_decoders_accepts_known_drivers() -> None:
    settings = Settings(decoders=[DecoderConfig(name="a", driver="sim")])
    validate_decoders(settings, {"sim": object})


def test_decoder_unknown_key_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "stams.toml"
    path.write_text(
        DECODERS_TOML.replace('driver = "kiss_tcp"', 'driver = "kiss_tcp"\ndriver_typo = "x"'),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError) as excinfo:
        load_settings(path)
    assert excinfo.value.field == "decoders[0].driver_typo"
