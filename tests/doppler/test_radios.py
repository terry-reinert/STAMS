"""Tests for radio control over the devices selected for a pass."""

import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest

from stams.catalog.models import Satellite, Transponder
from stams.config import DeviceConfig, Location, SatelliteConfig, Settings
from stams.doppler.engine import TuneDecision
from stams.doppler.frames import Side
from stams.doppler.radios import RadioControl, RadioError, failure_text
from stams.drivers.errors import CommandRejected, CommandUnsupported
from stams.drivers.health import DeviceState
from stams.drivers.radio import Mode, Role, Vfo
from stams.drivers.sim_radio import SimRadio
from stams.drivers.sim_rotator import SimRotator
from stams.station.roles import Selection
from stams.station.station import Station

UP_HZ = 145_850_000
DOWN_HZ = 436_795_000


def fm_transponder(subtone_hz: float | None = 67.0) -> Transponder:
    return Transponder(
        uuid="fm-1",
        norad_id=1,
        description="FM",
        kind="transceiver",
        uplink_low_hz=UP_HZ,
        uplink_high_hz=UP_HZ,
        downlink_low_hz=DOWN_HZ,
        downlink_high_hz=DOWN_HZ,
        uplink_mode="FM",
        downlink_mode="FM",
        inverting=False,
        baud=None,
        subtone_hz=subtone_hz,
        callsign=None,
        status="active",
        source="test",
    )


def three_radio_settings() -> Settings:
    return Settings(
        location=Location(name="Home", latitude=40.0, longitude=-105.0, elevation_m=1600),
        devices=[
            DeviceConfig(
                name="rig",
                driver="sim_radio",
                roles=[Role.UPLINK, Role.DOWNLINK],
                settings={"full_duplex": True, "coverage_mhz": [(144, 148), (430, 450)]},
            ),
            DeviceConfig(
                name="sdr",
                driver="sim_radio",
                roles=[Role.DOWNLINK],
                settings={"full_duplex": False, "coverage_mhz": [(430, 440)]},
            ),
            DeviceConfig(
                name="hf",
                driver="sim_radio",
                roles=[Role.UPLINK],
                settings={"full_duplex": False, "coverage_mhz": [(1.8, 30)]},
            ),
        ],
    )


def decision(
    *,
    send_down: bool = True,
    send_up: bool = True,
    down_hz: int = 436_800_000,
    up_hz: int = 145_848_000,
) -> TuneDecision:
    return TuneDecision(
        f_down_sat=DOWN_HZ,
        f_up_sat=UP_HZ,
        f_down_radio=down_hz,
        f_up_radio=up_hz,
        send_down=send_down,
        send_up=send_up,
        intent=None,
    )


@pytest.fixture
async def station() -> AsyncIterator[Station]:
    settings = three_radio_settings()
    built = Station(lambda: settings, {"sim_radio": SimRadio}, {"sim_rotator": SimRotator})
    await built.start()
    yield built
    await built.stop()


@pytest.fixture
def sims(station: Station) -> dict[str, Any]:
    return {s.name: s.device for s in station.devices}


@pytest.fixture
def selection(station: Station) -> Selection:
    satellite = Satellite(
        norad_id=1,
        name="X",
        elements=None,
        transponders=[],
        config=SatelliteConfig(norad_id=1),
    )
    return station.selection_for(satellite, fm_transponder())


@pytest.fixture
def control(station: Station, selection: Selection) -> RadioControl:
    return RadioControl(station, selection, fm_transponder())


def test_selection_picks_rig_for_both_roles_and_sdr_as_follower(selection):
    assert (selection.uplink, selection.downlink_primary) == ("rig", "rig")
    assert selection.downlink_followers == ["sdr"]


def test_control_exposes_devices_and_modes(control):
    assert (control.uplink, control.downlink, control.followers) == ("rig", "rig", ["sdr"])
    assert (control.down_mode, control.up_mode) == (Mode.FM, Mode.FM)
    assert control.retune_count == 0


async def test_assignment_maps_both_roles_to_main_and_sub(station, selection):
    a = station.assignment_for(selection)
    assert a["rig"].vfos == {Role.DOWNLINK: Vfo.MAIN, Role.UPLINK: Vfo.SUB}
    assert a["sdr"].vfos == {Role.DOWNLINK: Vfo.CURRENT}
    assert set(a) == {"rig", "sdr"}


async def test_configure_sets_modes_and_subtone(control, sims):
    await control.configure()
    assert sims["rig"].commands == [
        "configure downlink=MAIN uplink=SUB",
        "set_mode MAIN FM",
        "set_mode SUB FM",
        "set_subtone 67.0",
    ]
    assert sims["sdr"].commands == ["configure downlink=CURRENT", "set_mode CURRENT FM"]
    assert sims["hf"].commands == []


async def test_configure_clears_subtone_when_transponder_has_none(station, selection, sims):
    await RadioControl(station, selection, fm_transponder(subtone_hz=None)).configure()
    assert sims["rig"].commands[-1] == "set_subtone None"


async def test_configure_skips_tone_the_uplink_cannot_set(station, selection, sims):
    rig = sims["rig"]
    rig.capabilities = rig.capabilities.model_copy(update={"subtone": False})
    await RadioControl(station, selection, fm_transponder()).configure()
    assert not any(c.startswith("set_subtone") for c in rig.commands)


async def test_configure_sends_no_tone_clear_to_an_incapable_radio(station, selection, sims):
    rig = sims["rig"]
    rig.capabilities = rig.capabilities.model_copy(update={"subtone": False})
    calls: list[float | None] = []

    async def refuse(hz: float | None) -> None:
        calls.append(hz)
        raise CommandRejected("rig: tone refused")

    rig.set_subtone = refuse
    await RadioControl(station, selection, fm_transponder(subtone_hz=None)).configure()
    assert calls == []
    assert not any(c.startswith("set_subtone") for c in rig.commands)


async def test_configure_ignores_tone_a_capable_radio_does_not_implement(
    station, selection, sims, caplog
):
    rig = sims["rig"]

    async def missing(hz: float | None) -> None:
        raise NotImplementedError(f"rig: subtone {hz} not supported")

    rig.set_subtone = missing
    caplog.set_level(logging.DEBUG, logger="stams.doppler")
    await RadioControl(station, selection, fm_transponder()).configure()
    assert "subtone 67.0 not supported" in caplog.text
    assert station.supervisor("rig").health.state is DeviceState.CONNECTED


async def test_configure_skips_mode_the_catalog_does_not_name(station, selection, sims):
    transponder = fm_transponder().model_copy(update={"uplink_mode": "9k6", "downlink_mode": None})
    control = RadioControl(station, selection, transponder)
    assert (control.down_mode, control.up_mode) == (None, None)
    await control.configure()
    assert not any(c.startswith("set_mode") for c in sims["rig"].commands + sims["sdr"].commands)


async def test_configure_skips_a_mode_the_radio_does_not_offer(station, selection, sims, caplog):
    sdr = sims["sdr"]
    sdr.capabilities = sdr.capabilities.model_copy(update={"modes": [Mode.USB, Mode.LSB]})
    caplog.set_level(logging.WARNING, logger="stams.doppler")
    control = RadioControl(station, selection, fm_transponder())
    await control.configure()
    assert sdr.commands == ["configure downlink=CURRENT"]
    assert "sdr: does not offer FM; leaving CURRENT in its current mode" in caplog.text
    assert sims["rig"].commands[1:3] == ["set_mode MAIN FM", "set_mode SUB FM"]
    assert await control.tune(decision()) == ["rig", "sdr"]


async def test_configure_skips_an_uplink_mode_the_radio_does_not_offer(
    station, selection, sims, caplog
):
    rig = sims["rig"]
    rig.capabilities = rig.capabilities.model_copy(update={"modes": [Mode.USB]})
    caplog.set_level(logging.WARNING, logger="stams.doppler")
    await RadioControl(station, selection, fm_transponder()).configure()
    assert rig.commands == ["configure downlink=MAIN uplink=SUB", "set_subtone 67.0"]
    assert "rig: does not offer FM; leaving MAIN in its current mode" in caplog.text
    assert "rig: does not offer FM; leaving SUB in its current mode" in caplog.text


async def test_tune_sends_downlink_to_primary_and_followers_and_uplink_once(control, sims):
    tuned = await control.tune(decision())
    assert sims["rig"].commands == ["set_frequency MAIN 436800000", "set_frequency SUB 145848000"]
    assert sims["sdr"].commands == ["set_frequency CURRENT 436800000"]
    assert sims["hf"].commands == []
    assert tuned == ["rig", "sdr"]
    assert control.retune_count == 3


async def test_tune_skips_sides_not_flagged(control, sims):
    assert await control.tune(decision(send_down=False, send_up=False)) == []
    assert await control.tune(decision(send_down=False)) == ["rig"]
    assert sims["rig"].commands == ["set_frequency SUB 145848000"]
    assert sims["sdr"].commands == []
    assert await control.tune(decision(send_up=False)) == ["rig", "sdr"]
    assert sims["rig"].commands[-1] == "set_frequency MAIN 436800000"
    assert control.retune_count == 3


async def test_follower_failure_does_not_stop_primary(control, sims):
    with pytest.raises(RadioError) as info:
        await control.tune(decision(down_hz=445_000_000))
    assert info.value.device == "sdr"
    assert isinstance(info.value.cause, CommandRejected)
    assert str(info.value).startswith("sdr: ")
    assert info.value.__cause__ is info.value.cause
    assert sims["rig"].commands == ["set_frequency MAIN 445000000", "set_frequency SUB 145848000"]
    assert sims["sdr"].commands == []
    assert control.retune_count == 2
    assert info.value.failed_sides == frozenset()


async def test_first_failure_is_raised_after_every_device_is_tried(station, control, sims):
    await station.supervisor("sdr").stop()
    with pytest.raises(RadioError) as info:
        await control.tune(decision(down_hz=452_000_000))
    assert info.value.device == "rig"
    assert isinstance(info.value.cause, CommandRejected)
    assert sims["rig"].commands == ["set_frequency SUB 145848000"]
    assert sims["sdr"].commands == []
    assert control.retune_count == 1


async def test_read_uses_primary_dial(control, sims):
    await control.tune(decision())
    sims["rig"].turn_dial(Vfo.MAIN, 500)
    assert await control.read(Side.DOWNLINK) == 436_800_500
    assert await control.read(Side.UPLINK) == 145_848_000


async def test_read_and_can_read_without_a_device(station, sims):
    selection = Selection(
        uplink=None, downlink_primary="sdr", downlink_followers=[], rotator=None, reasons=[]
    )
    control = RadioControl(station, selection, fm_transponder())
    assert await control.read(Side.UPLINK) is None
    assert control.can_read(Side.UPLINK) is False
    assert control.can_read(Side.DOWNLINK) is True
    await control.tune(decision())
    assert sims["sdr"].commands == ["set_frequency CURRENT 436800000"]
    assert control.retune_count == 1


async def test_can_read_follows_vfo_readback(control, sims):
    rig = sims["rig"]
    rig.capabilities = rig.capabilities.model_copy(update={"vfo_readback": False})
    assert control.can_read(Side.DOWNLINK) is False
    assert control.can_read(Side.UPLINK) is False


async def test_failed_sides_name_the_primary_downlink(control, sims):
    with pytest.raises(RadioError) as info:
        await control.tune(decision(down_hz=452_000_000))
    assert info.value.failed_sides == frozenset({Side.DOWNLINK})
    assert sims["rig"].commands == ["set_frequency SUB 145848000"]


async def test_failed_sides_name_the_uplink(control, sims):
    with pytest.raises(RadioError) as info:
        await control.tune(decision(up_hz=150_000_000))
    assert info.value.device == "rig"
    assert info.value.failed_sides == frozenset({Side.UPLINK})
    assert sims["rig"].commands == ["set_frequency MAIN 436800000"]
    assert sims["sdr"].commands == ["set_frequency CURRENT 436800000"]


async def test_tune_leaves_skipped_radios_untouched(control, sims):
    assert await control.tune(decision(), skip={"sdr"}) == ["rig"]
    assert sims["sdr"].commands == []
    assert sims["rig"].commands == ["set_frequency MAIN 436800000", "set_frequency SUB 145848000"]
    assert control.retune_count == 2


async def test_errors_hold_every_failed_radio(station, control):
    await station.supervisor("sdr").stop()
    with pytest.raises(RadioError) as info:
        await control.tune(decision(down_hz=452_000_000))
    assert list(info.value.errors) == ["rig", "sdr"]
    assert info.value.errors["rig"] is info.value.cause
    assert "device is disconnected" in str(info.value.errors["sdr"])


async def test_single_failure_errors_hold_that_radio(control):
    with pytest.raises(RadioError) as info:
        await control.tune(decision(down_hz=445_000_000))
    assert info.value.errors == {"sdr": info.value.cause}


async def test_configure_tries_every_radio_and_names_each_failure(station, control, sims):
    await station.supervisor("rig").stop()
    with pytest.raises(RadioError) as info:
        await control.configure()
    assert info.value.device == "rig"
    assert str(info.value) == "rig: device is disconnected"
    assert list(info.value.errors) == ["rig"]
    assert info.value.failed_sides == frozenset()
    assert sims["sdr"].commands == ["configure downlink=CURRENT", "set_mode CURRENT FM"]


async def test_configure_only_the_named_radios(control, sims):
    await control.configure({"sdr"})
    assert sims["rig"].commands == []
    assert sims["sdr"].commands == ["configure downlink=CURRENT", "set_mode CURRENT FM"]
    assert control.devices == ["rig", "sdr"]


async def test_removed_radio_is_a_radio_error(station, control):
    station.devices = [s for s in station.devices if s.name != "rig"]
    with pytest.raises(RadioError) as info:
        control.can_read(Side.DOWNLINK)
    assert info.value.device == "rig"
    assert isinstance(info.value.cause, KeyError)
    with pytest.raises(RadioError) as info:
        await control.configure({"rig"})
    assert isinstance(info.value.cause, KeyError)


def test_failure_text_names_the_radio_once():
    assert failure_text("rig", RuntimeError("rig: device is disconnected")) == (
        "rig: device is disconnected"
    )
    assert failure_text("rig", RuntimeError("tone refused")) == "rig: tone refused"
    assert failure_text("rig", KeyError("unknown device 'rig'")) == "rig: unknown device 'rig'"
    assert failure_text("rig", RuntimeError("rigger: x")) == "rig: rigger: x"


async def test_read_failure_names_the_radio_and_side(station, control):
    await station.supervisor("rig").stop()
    with pytest.raises(RadioError) as info:
        await control.read(Side.UPLINK)
    assert info.value.device == "rig"
    assert info.value.failed_sides == frozenset({Side.UPLINK})


async def test_set_recording_reaches_only_recording_capable_radios(control, sims):
    sims["sdr"].capabilities = sims["sdr"].capabilities.model_copy(update={"recording": False})
    assert control.recording_devices == ["rig"]
    await control.set_recording(True)
    await control.set_recording(False)
    assert sims["rig"].commands == ["recording on", "recording off"]
    assert sims["sdr"].commands == []
    assert sims["hf"].commands == []


async def test_set_recording_limits_itself_to_the_devices_asked_for(control, sims):
    assert control.recording_devices == ["rig", "sdr"]
    await control.set_recording(True, ["sdr"])
    assert sims["rig"].commands == []
    assert sims["sdr"].commands == ["recording on"]


async def test_set_recording_tries_every_radio_and_names_all_failures(control, sims):
    async def refuse(on: bool) -> None:
        raise CommandRejected(f"recording {on} refused")

    async def broken(on: bool) -> None:
        raise OSError("link down")

    sims["rig"].set_recording = refuse
    sims["sdr"].set_recording = broken
    with pytest.raises(RadioError) as info:
        await control.set_recording(True)
    assert list(info.value.errors) == ["rig", "sdr"]
    assert info.value.device == "rig"
    assert isinstance(info.value.errors["sdr"], OSError)


async def test_set_recording_tries_the_rest_after_a_failure(control, sims):
    async def refuse(on: bool) -> None:
        raise CommandRejected("refused")

    sims["rig"].set_recording = refuse
    with pytest.raises(RadioError):
        await control.set_recording(True)
    assert sims["sdr"].commands == ["recording on"]


async def test_set_recording_ignores_unsupported(control, sims, station, caplog):
    async def missing(on: bool) -> None:
        raise NotImplementedError("rig: recording not supported")

    sims["rig"].set_recording = missing
    caplog.set_level(logging.DEBUG, logger="stams.doppler")
    await control.set_recording(True)
    assert "recording" in caplog.text
    assert sims["sdr"].commands == ["recording on"]
    assert station.supervisor("rig").health.state is DeviceState.CONNECTED


async def test_set_recording_names_a_disconnected_radio_and_tries_the_rest(station, control, sims):
    await station.supervisor("sdr").stop()
    with pytest.raises(RadioError, match="sdr: device is disconnected") as info:
        await control.set_recording(True)
    assert list(info.value.errors) == ["sdr"]
    assert sims["rig"].commands == ["recording on"]


async def test_recording_devices_leave_out_a_radio_the_station_lost(control, station):
    station.supervisor = lambda name: (_ for _ in ()).throw(KeyError(name))
    assert control.recording_devices == []


async def test_set_recording_ignores_a_typed_unsupported_refusal(control, sims, caplog):
    async def missing(on: bool) -> None:
        raise CommandUnsupported("rig: no recorder")

    sims["rig"].set_recording = missing
    caplog.set_level(logging.DEBUG, logger="stams.doppler")
    await control.set_recording(True)
    assert "no recorder" in caplog.text
    assert sims["sdr"].commands == ["recording on"]


async def test_set_recording_counts_a_plain_refusal_worded_not_supported_as_a_failure(
    control, sims
):
    async def refuse(on: bool) -> None:
        raise CommandRejected("rig: recording not supported")

    sims["rig"].set_recording = refuse
    with pytest.raises(RadioError) as info:
        await control.set_recording(True)
    assert list(info.value.errors) == ["rig"]
