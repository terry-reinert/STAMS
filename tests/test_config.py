"""Tests for settings models and the stams.toml round trip."""

import os
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from stams.config import (
    PttPolicy,
    Settings,
    default_data_dir,
    default_settings,
    load_settings,
    save_settings,
)
from stams.drivers.radio import FrequencyRange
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
