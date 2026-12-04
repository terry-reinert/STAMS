"""Tests for the station."""

import logging
from typing import Any

import pytest

from stams.catalog.models import Satellite
from stams.config import (
    DeviceConfig,
    Location,
    PttPolicy,
    RolesConfig,
    SatelliteConfig,
    Settings,
    validate_drivers,
)
from stams.drivers.errors import CommandRejected
from stams.drivers.radio import Mode, Role, Vfo
from stams.drivers.rotator import AzEl
from stams.drivers.sim_radio import SimRadio
from stams.drivers.sim_rotator import SimRotator
from stams.errors import ConfigError
from stams.station.roles import Selection
from stams.station.station import PttForbidden, Station
from tests.station.test_roles import make_transponder


def driver(station: Station, name: str) -> Any:
    return station.supervisor(name).device


RADIOS: dict[str, type] = {"sim_radio": SimRadio}
ROTATORS: dict[str, type] = {"sim_rotator": SimRotator}


def make_settings(
    policy: PttPolicy = PttPolicy.NEVER, radio_cfg: DeviceConfig | None = None
) -> Settings:
    radio = radio_cfg or DeviceConfig(
        name="ic9100", driver="sim_radio", roles=[Role.UPLINK, Role.DOWNLINK]
    )
    return Settings(
        location=Location(name="Home", latitude=40.0, longitude=-105.0, elevation_m=1600),
        devices=[radio, DeviceConfig(name="g5500", driver="sim_rotator", roles=[Role.ROTATOR])],
        ptt_policy=policy,
    )


async def started(settings: Settings) -> Station:
    station = Station(lambda: settings, RADIOS, ROTATORS)
    await station.start()
    return station


async def test_station_ptt_forbidden_by_default(caplog):
    station = await started(make_settings())
    caplog.set_level(logging.INFO, logger="stams.station")
    with pytest.raises(PttForbidden):
        await station.set_ptt("ic9100", True)
    assert "ptt True requested on ic9100 (policy never)" in caplog.text
    assert driver(station, "ic9100").commands == []
    await station.stop()


async def test_station_ptt_allowed_when_manual():
    station = await started(make_settings(PttPolicy.MANUAL))
    await station.set_ptt("ic9100", True)
    assert driver(station, "ic9100").commands[-1] == "ptt on"
    await station.stop()


async def test_station_ptt_policy_is_read_live():
    settings = make_settings()
    station = await started(settings)
    settings.ptt_policy = PttPolicy.MANUAL
    await station.set_ptt("ic9100", True)
    assert driver(station, "ic9100").commands[-1] == "ptt on"
    await station.stop()


async def test_station_unkey_allowed_under_never():
    station = await started(make_settings())
    await station.set_ptt("ic9100", False)
    assert driver(station, "ic9100").commands[-1] == "ptt off"
    await station.stop()


def test_duplicate_device_names_rejected():
    cfg = DeviceConfig(name="g5500", driver="sim_radio")
    settings = make_settings(radio_cfg=cfg)
    with pytest.raises(ConfigError) as info:
        validate_drivers(settings, RADIOS, ROTATORS)
    assert info.value.field == "devices[1].name"


def test_unknown_driver_rejected_at_load():
    settings = make_settings(radio_cfg=DeviceConfig(name="x", driver="nope"))
    with pytest.raises(ConfigError) as direct:
        validate_drivers(settings, RADIOS, ROTATORS)
    assert direct.value.field == "devices[0].driver"
    with pytest.raises(ConfigError) as via_station:
        Station(lambda: settings, RADIOS, ROTATORS)
    assert via_station.value.field == "devices[0].driver"


def test_preference_naming_unknown_device_rejected():
    settings = make_settings().model_copy(
        update={"roles": RolesConfig(preference={Role.DOWNLINK: ["ic9100", "gone"]})}
    )
    with pytest.raises(ConfigError) as info:
        validate_drivers(settings, RADIOS, ROTATORS)
    assert info.value.field == "roles.preference.downlink[1]"
    assert "'gone'" in info.value.message


def test_device_override_naming_unknown_device_rejected():
    satellites = [
        SatelliteConfig(norad_id=1),
        SatelliteConfig(norad_id=25544, device_overrides={Role.UPLINK: "gone"}),
    ]
    settings = make_settings().model_copy(update={"satellites": satellites})
    with pytest.raises(ConfigError) as info:
        validate_drivers(settings, RADIOS, ROTATORS)
    assert info.value.field == "satellites[1].device_overrides.uplink"
    assert "'gone'" in info.value.message


@pytest.mark.parametrize(
    ("role", "device"), [(Role.ROTATOR, "ic9100"), (Role.UPLINK, "g5500"), (Role.DOWNLINK, "g5500")]
)
def test_device_override_naming_device_without_the_role_rejected(role: Role, device: str):
    satellites = [SatelliteConfig(norad_id=25544, device_overrides={role: device})]
    settings = make_settings().model_copy(update={"satellites": satellites})
    with pytest.raises(ConfigError) as info:
        validate_drivers(settings, RADIOS, ROTATORS)
    assert info.value.field == f"satellites[0].device_overrides.{role.value}"
    assert info.value.message == f"override for {role.value} names {device}, which lacks that role"


def test_references_to_configured_devices_accepted():
    settings = make_settings().model_copy(
        update={
            "roles": RolesConfig(preference={Role.UPLINK: ["ic9100"], Role.ROTATOR: ["g5500"]}),
            "satellites": [SatelliteConfig(norad_id=1, device_overrides={Role.ROTATOR: "g5500"})],
        }
    )
    validate_drivers(settings, RADIOS, ROTATORS)


async def test_station_selection_uses_capability_coverage_when_config_has_none():
    settings = make_settings()
    station = await started(settings)
    summaries = {s.name: s for s in station.summaries()}
    assert summaries["ic9100"].coverage[Role.UPLINK][0].low_hz == 144_000_000
    assert summaries["ic9100"].full_duplex is True
    assert summaries["g5500"].coverage == {}
    assert summaries["g5500"].full_duplex is False
    satellite = Satellite(
        norad_id=25544,
        name="ISS",
        elements=None,
        transponders=[],
        config=SatelliteConfig(norad_id=25544),
    )
    selection = station.selection_for(satellite, make_transponder())
    assert selection.uplink == "ic9100"
    assert selection.downlink_primary == "ic9100"
    assert selection.rotator == "g5500"
    await station.stop()


async def test_station_config_coverage_wins_over_capabilities():
    cfg = DeviceConfig(
        name="ic9100",
        driver="sim_radio",
        roles=[Role.UPLINK, Role.DOWNLINK],
        coverage={Role.UPLINK: [{"low_hz": 1_000_000, "high_hz": 2_000_000}]},
    )
    station = Station(lambda: make_settings(radio_cfg=cfg), RADIOS, ROTATORS)
    coverage = {s.name: s for s in station.summaries()}["ic9100"].coverage
    assert list(coverage) == [Role.UPLINK]
    assert coverage[Role.UPLINK][0].high_hz == 2_000_000


async def test_station_selection_applies_satellite_overrides():
    station = await started(make_settings())
    satellite = Satellite(
        norad_id=1,
        name="X",
        elements=None,
        transponders=[],
        config=SatelliteConfig(norad_id=1, device_overrides={Role.ROTATOR: "g5500"}),
    )
    selection = station.selection_for(satellite, make_transponder())
    assert [r.text for r in selection.reasons if r.device == "g5500"] == ["operator override"]
    await station.stop()


async def test_station_manual_operations_reach_drivers():
    station = await started(make_settings())
    await station.manual_frequency("ic9100", Vfo.MAIN, 145_900_000)
    await station.manual_mode("ic9100", Vfo.MAIN, Mode.USB)
    await station.manual_rotor("g5500", AzEl(azimuth_deg=10, elevation_deg=20))
    await station.manual_park("g5500")
    radio = driver(station, "ic9100")
    assert "set_frequency MAIN 145900000" in radio.commands
    assert any(c.startswith("set_mode MAIN") for c in radio.commands)
    await station.stop()


@pytest.mark.parametrize(
    ("az", "el", "message"),
    [
        (9999, 10, r"azimuth 9999.0 is outside 0.0 to 450.0"),
        (-1, 10, r"azimuth -1.0 is outside 0.0 to 450.0"),
        (90, -50, r"elevation -50.0 is outside 0.0 to 180.0"),
        (90, 181, r"elevation 181.0 is outside 0.0 to 180.0"),
    ],
)
async def test_station_manual_rotor_rejects_targets_outside_limits(
    az: float, el: float, message: str
):
    station = await started(make_settings())
    supervisor = station.supervisor("g5500")
    rotator = driver(station, "g5500")
    with pytest.raises(CommandRejected, match=rf"g5500: {message}"):
        await station.manual_rotor("g5500", AzEl(azimuth_deg=az, elevation_deg=el))
    assert rotator._target == AzEl(azimuth_deg=0, elevation_deg=0)
    assert supervisor.health.state.value == "connected"
    await station.stop()


async def test_station_manual_rotor_accepts_targets_on_the_limits():
    station = await started(make_settings())
    await station.manual_rotor("g5500", AzEl(azimuth_deg=450, elevation_deg=180))
    await station.manual_rotor("g5500", AzEl(azimuth_deg=0, elevation_deg=0))
    await station.stop()


def with_offsets(az: float, el: float) -> Settings:
    settings = make_settings()
    rotator = settings.devices[1].model_copy(update={"az_offset_deg": az, "el_offset_deg": el})
    return settings.model_copy(update={"devices": [settings.devices[0], rotator]})


async def test_station_manual_rotor_adds_the_offsets():
    station = await started(with_offsets(10, -5))
    await station.manual_rotor("g5500", AzEl(azimuth_deg=100, elevation_deg=20))
    assert driver(station, "g5500")._target == AzEl(azimuth_deg=110, elevation_deg=15)
    await station.stop()


async def test_station_manual_rotor_checks_limits_after_the_offsets():
    station = await started(with_offsets(10, -5))
    await station.manual_rotor("g5500", AzEl(azimuth_deg=-10, elevation_deg=5))
    assert driver(station, "g5500")._target == AzEl(azimuth_deg=0, elevation_deg=0)
    with pytest.raises(CommandRejected, match=r"g5500: azimuth 445.0 is outside -10.0 to 440.0"):
        await station.manual_rotor("g5500", AzEl(azimuth_deg=445, elevation_deg=10))
    with pytest.raises(CommandRejected, match=r"g5500: elevation 0.0 is outside 5.0 to 185.0"):
        await station.manual_rotor("g5500", AzEl(azimuth_deg=90, elevation_deg=0))
    await station.stop()


async def test_station_rotor_position_subtracts_the_offsets():
    station = await started(with_offsets(10, -5))
    assert await station.rotor_position("g5500") == AzEl(azimuth_deg=-10, elevation_deg=5)
    await station.stop()


async def test_station_rotor_position_reads_a_rotator_and_refuses_a_radio():
    station = await started(make_settings())
    assert await station.rotor_position("g5500") == AzEl(azimuth_deg=0, elevation_deg=0)
    radio = driver(station, "ic9100")
    with pytest.raises(CommandRejected, match="ic9100: not a rotator"):
        await station.rotor_position("ic9100")
    assert radio.commands == []
    assert station.supervisor("ic9100").health.state.value == "connected"
    await station.stop()


async def test_station_unknown_device_name_is_clear_key_error():
    station = Station(make_settings, RADIOS, ROTATORS)
    with pytest.raises(KeyError, match=r"unknown device 'nope'.*ic9100"):
        await station.manual_park("nope")


def test_sim_rotator_resolves_by_rotator_role():
    settings = Settings(
        location=Location(name="Home", latitude=40.0, longitude=-105.0, elevation_m=1600),
        devices=[
            DeviceConfig(name="r", driver="sim", roles=[Role.UPLINK]),
            DeviceConfig(name="g", driver="sim", roles=[Role.ROTATOR]),
        ],
    )
    station = Station(lambda: settings, {"sim": SimRadio}, {"sim": SimRotator})
    assert isinstance(driver(station, "r"), SimRadio)
    assert isinstance(driver(station, "g"), SimRotator)


def test_device_with_rotator_and_radio_roles_rejected():
    cfg = DeviceConfig(name="x", driver="sim_radio", roles=[Role.ROTATOR, Role.DOWNLINK])
    with pytest.raises(ConfigError) as info:
        validate_drivers(make_settings(radio_cfg=cfg), RADIOS, ROTATORS)
    assert info.value.field == "devices[0].roles"


def test_unknown_rotator_driver_rejected():
    cfg = DeviceConfig(name="x", driver="sim_radio", roles=[Role.ROTATOR])
    with pytest.raises(ConfigError) as info:
        validate_drivers(make_settings(radio_cfg=cfg), RADIOS, ROTATORS)
    assert info.value.field == "devices[0].driver"


async def test_health_callback_reaches_kept_and_added_devices_once() -> None:
    settings = make_settings()
    station = Station(lambda: settings, RADIOS, ROTATORS)
    seen: list[tuple[str, str]] = []
    station.on_health(lambda name, health: seen.append((name, health.state.value)))
    await station.start()
    extra = DeviceConfig(name="extra", driver="sim_radio", roles=[Role.DOWNLINK])
    grown = settings.model_copy(update={"devices": [*settings.devices, extra]})
    seen.clear()
    await station.replace_devices(Station(lambda: grown, RADIOS, ROTATORS))
    assert seen == [("extra", "connecting"), ("extra", "connected")]
    seen.clear()
    await station.stop()
    assert sorted(seen) == sorted((d.name, "disconnected") for d in grown.devices)


def _satellite(overrides: dict[Role, str]) -> Satellite:
    return Satellite(
        norad_id=1,
        name="X",
        elements=None,
        transponders=[],
        config=SatelliteConfig(norad_id=1, device_overrides=overrides),
    )


async def test_station_rotator_for_uses_override_then_preference():
    settings = make_settings()
    settings.devices.append(DeviceConfig(name="az2", driver="sim_rotator", roles=[Role.ROTATOR]))
    settings.roles = RolesConfig(preference={Role.ROTATOR: ["az2"]})
    station = Station(lambda: settings, RADIOS, ROTATORS)
    assert station.rotator_for(_satellite({})) == "az2"
    assert station.rotator_for(_satellite({Role.ROTATOR: "g5500"})) == "g5500"


async def test_station_rotator_for_is_none_without_a_rotator():
    settings = make_settings()
    settings.devices = settings.devices[:1]
    station = Station(lambda: settings, RADIOS, ROTATORS)
    assert station.rotator_for(_satellite({})) is None


def test_assignment_for_gives_vfos_by_roles_held():
    station = Station(make_settings, RADIOS, ROTATORS)
    both = Selection(
        uplink="a", downlink_primary="a", downlink_followers=["b"], rotator=None, reasons=[]
    )
    assert {n: (a.roles, a.vfos) for n, a in station.assignment_for(both).items()} == {
        "a": ([Role.DOWNLINK, Role.UPLINK], {Role.DOWNLINK: Vfo.MAIN, Role.UPLINK: Vfo.SUB}),
        "b": ([Role.DOWNLINK], {Role.DOWNLINK: Vfo.CURRENT}),
    }
    split = Selection(
        uplink="up", downlink_primary="down", downlink_followers=[], rotator="g5500", reasons=[]
    )
    assert {n: (a.roles, a.vfos) for n, a in station.assignment_for(split).items()} == {
        "down": ([Role.DOWNLINK], {Role.DOWNLINK: Vfo.CURRENT}),
        "up": ([Role.UPLINK], {Role.UPLINK: Vfo.CURRENT}),
    }
    follower_uplink = Selection(
        uplink="b", downlink_primary="a", downlink_followers=["b"], rotator=None, reasons=[]
    )
    assert station.assignment_for(follower_uplink)["b"].vfos == {
        Role.DOWNLINK: Vfo.MAIN,
        Role.UPLINK: Vfo.SUB,
    }
    none = Selection(
        uplink=None, downlink_primary=None, downlink_followers=[], rotator=None, reasons=[]
    )
    assert station.assignment_for(none) == {}
