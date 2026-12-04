"""Tests for the simulated radio."""

import pytest

from stams.drivers.errors import CommandRejected
from stams.drivers.health import DeviceState
from stams.drivers.radio import Mode, Radio, Role, RoleAssignment, Vfo
from stams.drivers.sim_radio import SimRadio, SimRadioSettings


@pytest.fixture
async def radio():
    sim = SimRadio("sim", SimRadioSettings())
    await sim.connect()
    return sim


def test_sim_radio_satisfies_protocol():
    assert isinstance(SimRadio("sim", SimRadioSettings()), Radio)


async def test_sim_radio_set_get_frequency_round_trip(radio):
    await radio.set_frequency(Vfo.MAIN, 145_900_000)
    assert await radio.get_frequency(Vfo.MAIN) == 145_900_000
    assert await radio.get_frequency(Vfo.A) == 145_900_000
    assert await radio.get_frequency(Vfo.CURRENT) == 145_900_000
    assert await radio.get_frequency(Vfo.SUB) == 435_000_000
    assert "set_frequency MAIN 145900000" in radio.commands


async def test_sim_radio_turn_dial_changes_readback(radio):
    await radio.set_frequency(Vfo.SUB, 435_500_000)
    radio.turn_dial(Vfo.B, 1_500)
    assert await radio.get_frequency(Vfo.SUB) == 435_501_500
    assert radio.commands == ["set_frequency SUB 435500000"]


async def test_sim_radio_rejects_out_of_coverage(radio):
    with pytest.raises(CommandRejected, match=r"SUB.*100000000"):
        await radio.set_frequency(Vfo.SUB, 100_000_000)
    assert await radio.get_frequency(Vfo.SUB) == 435_000_000


async def test_sim_radio_mode_and_ptt_and_subtone(radio):
    await radio.set_mode(Vfo.MAIN, Mode.USB)
    await radio.set_ptt(True)
    await radio.set_subtone(67.0)
    await radio.set_ptt(False)
    assert await radio.get_mode(Vfo.A) is Mode.USB
    assert await radio.get_mode(Vfo.SUB) is Mode.FM
    assert radio.commands == ["set_mode MAIN USB", "ptt on", "set_subtone 67.0", "ptt off"]


async def test_sim_radio_configure_records_assignment(radio):
    assignment = RoleAssignment(
        roles=[Role.UPLINK, Role.DOWNLINK], vfos={Role.UPLINK: Vfo.MAIN, Role.DOWNLINK: Vfo.SUB}
    )
    await radio.configure(assignment)
    assert radio.commands == ["configure uplink=MAIN downlink=SUB"]


def test_sim_radio_capabilities_follow_settings():
    sim = SimRadio("sim", SimRadioSettings(full_duplex=False, coverage_mhz=[(144, 146)]))
    caps = sim.capabilities
    assert caps.full_duplex is False
    assert caps.coverage[Role.UPLINK] == caps.coverage[Role.DOWNLINK]
    assert caps.coverage[Role.UPLINK][0].low_hz == 144_000_000
    assert caps.coverage[Role.UPLINK][0].high_hz == 146_000_000
    assert set(caps.modes) == set(Mode)


async def test_sim_radio_health_and_not_connected():
    sim = SimRadio("sim", SimRadioSettings())
    assert sim.health().state is DeviceState.DISCONNECTED
    with pytest.raises(RuntimeError, match="not connected"):
        await sim.get_frequency(Vfo.MAIN)
    await sim.connect()
    assert sim.health().state is DeviceState.CONNECTED
    await sim.close()
    assert sim.health().state is DeviceState.DISCONNECTED
    with pytest.raises(RuntimeError, match="not connected"):
        await sim.set_ptt(True)


async def test_sim_radio_subtone_requires_capability(radio):
    radio.capabilities = radio.capabilities.model_copy(update={"subtone": False})
    with pytest.raises(NotImplementedError, match="subtone not supported"):
        await radio.set_subtone(67.0)
    assert radio.commands == []


async def test_sim_radio_turn_dial_bypasses_coverage(radio):
    radio.turn_dial(Vfo.MAIN, 50_000_000)
    assert await radio.get_frequency(Vfo.MAIN) == 195_800_000


def test_sim_radio_coverage_lists_are_independent():
    caps = SimRadio("sim", SimRadioSettings()).capabilities
    assert caps.coverage[Role.UPLINK] is not caps.coverage[Role.DOWNLINK]


async def test_sim_radio_records_recording(radio):
    await radio.set_recording(True)
    await radio.set_recording(False)
    assert radio.commands == ["recording on", "recording off"]


async def test_sim_radio_recording_requires_capability(radio):
    radio.capabilities = radio.capabilities.model_copy(update={"recording": False})
    with pytest.raises(NotImplementedError, match="recording not supported"):
        await radio.set_recording(True)
    assert radio.commands == []
