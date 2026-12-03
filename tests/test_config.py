"""Tests for settings models and the stams.toml round trip."""

from pathlib import Path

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
    save_settings(original, target)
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
    assert settings.location.name == "Unset"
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
