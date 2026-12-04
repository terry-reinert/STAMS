"""Tests for the hamlib_net radio driver, against a byte-exact fake Hamlib daemon."""

import asyncio
import logging
from importlib.metadata import entry_points

import pytest

from stams.drivers.errors import CommandRejected
from stams.drivers.hamlib_net import HamlibNetRadio, HamlibNetSettings, HamlibProfile
from stams.drivers.health import DeviceState
from stams.drivers.radio import FrequencyRange, Mode, Radio, Role, RoleAssignment, Vfo
from tests.drivers.fakes import FakeHamlibDaemon

CONNECT = [b"+\\chk_vfo\n", b"+\\dump_state\n"]
OK = "RPRT 0\n"


@pytest.fixture
async def make_server():
    servers: list[FakeHamlibDaemon] = []

    async def make(chk_vfo: int = 0) -> FakeHamlibDaemon:
        fake = FakeHamlibDaemon(chk_vfo=chk_vfo)
        await fake.start()
        servers.append(fake)
        return fake

    yield make
    for fake in servers:
        await fake.stop()


@pytest.fixture
async def server(make_server):
    return await make_server()


@pytest.fixture
async def make_radio():
    radios: list[HamlibNetRadio] = []

    async def make(server: FakeHamlibDaemon, timeout_s: float = 0.5, **overrides) -> HamlibNetRadio:
        settings = HamlibNetSettings(port=server.port, timeout_s=timeout_s, **overrides)
        radio = HamlibNetRadio("rig", settings)
        radios.append(radio)
        await radio.connect()
        return radio

    yield make
    for radio in radios:
        await radio.close()


def test_satisfies_protocol():
    assert isinstance(HamlibNetRadio("rig", HamlibNetSettings()), Radio)


def test_rejects_wrong_settings_type():
    with pytest.raises(TypeError):
        HamlibNetRadio("rig", object())  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize(
    ("profile", "port"),
    [
        (HamlibProfile.HAMLIB, 4532),
        (HamlibProfile.SDRPP, 4532),
        (HamlibProfile.SDROXIDE, 4532),
        (HamlibProfile.GQRX, 7356),
    ],
)
def test_default_port_follows_profile(profile, port):
    assert HamlibNetSettings(profile=profile).resolved_port == port


def test_explicit_port_wins():
    assert HamlibNetSettings(profile=HamlibProfile.GQRX, port=4000).resolved_port == 4000


def test_hamlib_capabilities():
    caps = HamlibNetRadio("rig", HamlibNetSettings()).capabilities
    full_range = [FrequencyRange(low_hz=100_000, high_hz=6_000_000_000)]
    assert (caps.ptt, caps.sat_mode, caps.subtone, caps.vfo_readback) == (True,) * 4
    assert not caps.full_duplex
    assert caps.modes == list(Mode)
    assert caps.coverage == {Role.UPLINK: full_range, Role.DOWNLINK: full_range}


@pytest.mark.parametrize("profile", [HamlibProfile.SDRPP, HamlibProfile.GQRX])
def test_receiver_profiles_are_downlink_only(profile):
    caps = HamlibNetRadio("sdr", HamlibNetSettings(profile=profile)).capabilities
    assert (caps.ptt, caps.sat_mode, caps.subtone) == (False, False, False)
    assert caps.modes == [Mode.FM, Mode.AM, Mode.USB, Mode.LSB, Mode.CW]
    assert caps.coverage.get(Role.UPLINK, []) == []
    assert caps.coverage[Role.DOWNLINK] == [FrequencyRange(low_hz=100_000, high_hz=6_000_000_000)]


def test_sdroxide_capabilities():
    caps = HamlibNetRadio("sdr", HamlibNetSettings(profile=HamlibProfile.SDROXIDE)).capabilities
    assert caps.ptt
    assert not caps.sat_mode
    assert not caps.subtone
    assert caps.modes == list(Mode)
    assert set(caps.coverage) == {Role.UPLINK, Role.DOWNLINK}


def test_coverage_and_duplex_follow_settings():
    settings = HamlibNetSettings(full_duplex=True, coverage_mhz=[(144, 148), (430, 440)])
    caps = HamlibNetRadio("rig", settings).capabilities
    assert caps.full_duplex
    assert caps.coverage[Role.DOWNLINK] == [
        FrequencyRange(low_hz=144_000_000, high_hz=148_000_000),
        FrequencyRange(low_hz=430_000_000, high_hz=440_000_000),
    ]


async def test_connect_sends_chk_vfo_then_dump_state(server, make_radio):
    radio = await make_radio(server)
    assert server.received == CONNECT
    assert radio.health().state is DeviceState.CONNECTED


@pytest.mark.parametrize("command", ["\\chk_vfo", "\\dump_state"])
async def test_connect_treats_unsupported_probe_as_no_vfo_tokens(make_server, make_radio, command):
    server = await make_server(chk_vfo=1)
    server.replies[command] = "RPRT -11\n"
    server.replies["F 145800000"] = OK
    radio = await make_radio(server)
    await radio.set_frequency(Vfo.CURRENT, 145_800_000)
    assert server.received[-1] == b"+F 145800000\n"


@pytest.mark.parametrize("reply", ["chk_vfo:\nRPRT 0\n", "chk_vfo:\nCHKVFO yes\nRPRT 0\n"])
async def test_malformed_chk_vfo_reply_faults(server, reply):
    server.replies["\\chk_vfo"] = reply
    radio = HamlibNetRadio("rig", HamlibNetSettings(port=server.port, timeout_s=0.5))
    with pytest.raises(OSError, match="rig: malformed chk_vfo reply"):
        await radio.connect()
    assert radio.health().state is DeviceState.FAULTED


async def test_refused_probes_connect_without_vfo_tokens(make_server, make_radio):
    server = await make_server(chk_vfo=1)
    server.replies["\\chk_vfo"] = "RPRT -1\n"
    server.replies["\\dump_state"] = "RPRT -1\n"
    server.replies["F 145800000"] = OK
    radio = await make_radio(server)
    assert radio.health().state is DeviceState.CONNECTED
    await radio.set_frequency(Vfo.CURRENT, 145_800_000)
    assert server.received[2:] == [b"+F 145800000\n"]


async def test_refused_dump_state_alone_clears_vfo_tokens(make_server, make_radio):
    server = await make_server(chk_vfo=1)
    server.replies["\\dump_state"] = "RPRT -1\n"
    server.replies["F 145800000"] = OK
    radio = await make_radio(server)
    await radio.set_frequency(Vfo.CURRENT, 145_800_000)
    assert server.received[2:] == [b"+F 145800000\n"]


async def test_connect_accepts_colon_form_of_chk_vfo(server, make_radio):
    server.replies["\\chk_vfo"] = "chk_vfo:\nChkVFO: 1\nRPRT 0\n"
    server.replies["F Main 145800000"] = OK
    radio = await make_radio(server)
    await radio.set_frequency(Vfo.MAIN, 145_800_000)
    assert server.received[-1] == b"+F Main 145800000\n"


async def test_connect_refused_dump_state_faults(server):
    server.replies["\\dump_state"] = "RPRT -5\n"
    radio = HamlibNetRadio("rig", HamlibNetSettings(port=server.port, timeout_s=0.5))
    with pytest.raises(OSError, match="daemon reported link error -5"):
        await radio.connect()
    assert radio.health().state is DeviceState.FAULTED


async def test_connect_failure_leaves_faulted_health(server):
    port = server.port
    await server.stop()
    radio = HamlibNetRadio("rig", HamlibNetSettings(port=port, timeout_s=0.5))
    with pytest.raises(OSError):
        await radio.connect()
    assert radio.health().state is DeviceState.FAULTED


@pytest.mark.parametrize(
    ("vfo", "token"),
    [
        (Vfo.MAIN, "Main"),
        (Vfo.SUB, "Sub"),
        (Vfo.A, "VFOA"),
        (Vfo.B, "VFOB"),
        (Vfo.CURRENT, "currVFO"),
    ],
)
async def test_set_frequency_sends_vfo_token_when_chk_vfo_on(make_server, make_radio, vfo, token):
    server = await make_server(chk_vfo=1)
    server.replies[f"F {token} 145800000"] = OK
    radio = await make_radio(server)
    await radio.set_frequency(vfo, 145_800_000)
    assert server.received[2:] == [f"+F {token} 145800000\n".encode()]


@pytest.mark.parametrize(
    ("vfo", "selection"),
    [(Vfo.MAIN, "V Main"), (Vfo.SUB, "V Sub"), (Vfo.A, "V VFOA"), (Vfo.B, "V VFOB")],
)
async def test_set_frequency_selects_vfo_first_when_chk_vfo_off(server, make_radio, vfo, selection):
    server.replies[selection] = OK
    server.replies["F 145800000"] = OK
    radio = await make_radio(server)
    await radio.set_frequency(vfo, 145_800_000)
    assert server.received[2:] == [f"+{selection}\n".encode(), b"+F 145800000\n"]


async def test_current_vfo_sends_nothing_extra_when_chk_vfo_off(server, make_radio):
    server.replies["F 145800000"] = OK
    radio = await make_radio(server)
    await radio.set_frequency(Vfo.CURRENT, 145_800_000)
    assert server.received[2:] == [b"+F 145800000\n"]


@pytest.mark.parametrize("profile", [HamlibProfile.SDRPP, HamlibProfile.GQRX])
@pytest.mark.parametrize("vfo", list(Vfo))
async def test_receiver_profiles_never_send_vfo_tokens(make_server, make_radio, profile, vfo):
    server = await make_server(chk_vfo=1)
    server.replies["F 145800000"] = OK
    radio = await make_radio(server, profile=profile)
    await radio.set_frequency(vfo, 145_800_000)
    assert server.received[2:] == [b"+F 145800000\n"]


async def test_sdroxide_uses_vfo_tokens_when_chk_vfo_on(make_server, make_radio):
    server = await make_server(chk_vfo=1)
    server.replies["F Sub 435000000"] = OK
    radio = await make_radio(server, profile=HamlibProfile.SDROXIDE)
    await radio.set_frequency(Vfo.SUB, 435_000_000)
    assert server.received[2:] == [b"+F Sub 435000000\n"]


async def test_sdroxide_warns_once_at_connect(server, make_radio, caplog):
    with caplog.at_level(logging.WARNING, logger="stams.drivers"):
        await make_radio(server, profile=HamlibProfile.SDROXIDE)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "satellite tracking" in warnings[0].getMessage()
    assert "rig" in warnings[0].getMessage()


async def test_hamlib_profile_does_not_warn(server, make_radio, caplog):
    with caplog.at_level(logging.WARNING, logger="stams.drivers"):
        await make_radio(server)
    assert caplog.records == []


@pytest.mark.parametrize("hz", [99_999, 6_000_000_001])
async def test_out_of_coverage_rejected_without_write(server, make_radio, hz):
    radio = await make_radio(server)
    with pytest.raises(CommandRejected, match="outside coverage"):
        await radio.set_frequency(Vfo.MAIN, hz)
    assert server.received == CONNECT
    assert radio.health().state is DeviceState.CONNECTED


async def test_coverage_edges_are_accepted(server, make_radio):
    server.replies["F 144000000"] = OK
    server.replies["F 148000000"] = OK
    radio = await make_radio(server, coverage_mhz=[(144, 148)])
    await radio.set_frequency(Vfo.CURRENT, 144_000_000)
    await radio.set_frequency(Vfo.CURRENT, 148_000_000)
    assert server.received[2:] == [b"+F 144000000\n", b"+F 148000000\n"]


async def test_get_frequency_parses_reply(make_server, make_radio):
    server = await make_server(chk_vfo=1)
    server.replies["f Sub"] = "get_freq: Sub\nFrequency: 435000000\nRPRT 0\n"
    radio = await make_radio(server)
    assert await radio.get_frequency(Vfo.SUB) == 435_000_000
    assert server.received[2:] == [b"+f Sub\n"]


async def test_get_frequency_accepts_decimal_reply(server, make_radio):
    server.replies["f"] = "get_freq:\nFrequency: 145800000.000000\nRPRT 0\n"
    radio = await make_radio(server)
    assert await radio.get_frequency(Vfo.CURRENT) == 145_800_000


async def test_malformed_frequency_reply_is_link_fault(server, make_radio):
    server.replies["f"] = "get_freq:\nFrequency: abc\nRPRT 0\n"
    radio = await make_radio(server)
    with pytest.raises(OSError, match="rig: malformed frequency reply"):
        await radio.get_frequency(Vfo.CURRENT)
    assert radio.health().state is DeviceState.FAULTED


async def test_health_reports_main_then_sub_frequency(server, make_radio):
    server.replies["V Main"] = OK
    server.replies["V Sub"] = OK
    server.replies["F 145800000"] = OK
    server.replies["f"] = "get_freq:\nFrequency: 435000000\nRPRT 0\n"
    radio = await make_radio(server)
    assert radio.health().last_value is None
    await radio.set_frequency(Vfo.MAIN, 145_800_000)
    assert radio.health().last_value == "main=145800000"
    await radio.get_frequency(Vfo.SUB)
    assert radio.health().last_value == "main=145800000 sub=435000000"
    assert radio.health().state is DeviceState.CONNECTED


async def test_health_labels_current_readback_with_selected_vfo(server, make_radio):
    server.replies["V Sub"] = OK
    server.replies["F 435000000"] = OK
    server.replies["f"] = "get_freq:\nFrequency: 435001000\nRPRT 0\n"
    radio = await make_radio(server)
    await radio.set_frequency(Vfo.SUB, 435_000_000)
    assert await radio.get_frequency(Vfo.CURRENT) == 435_001_000
    assert radio.health().last_value == "sub=435001000"


@pytest.mark.parametrize(
    ("mode", "wire"),
    [
        (Mode.USB, "USB 2400"),
        (Mode.LSB, "LSB 2400"),
        (Mode.CW, "CW 500"),
        (Mode.CWR, "CWR 500"),
        (Mode.FM, "FM 15000"),
        (Mode.AM, "AM 6000"),
        (Mode.DATA, "PKTUSB 3000"),
    ],
)
async def test_set_mode_sends_mode_and_passband(server, make_radio, mode, wire):
    server.replies[f"M {wire}"] = OK
    radio = await make_radio(server)
    await radio.set_mode(Vfo.CURRENT, mode)
    assert server.received[2:] == [f"+M {wire}\n".encode()]


async def test_set_mode_with_vfo_token(make_server, make_radio):
    server = await make_server(chk_vfo=1)
    server.replies["M Main USB 2400"] = OK
    radio = await make_radio(server)
    await radio.set_mode(Vfo.MAIN, Mode.USB)
    assert server.received[2:] == [b"+M Main USB 2400\n"]


async def test_sdroxide_sends_data_as_pktusb(server, make_radio):
    server.replies["M PKTUSB 3000"] = OK
    radio = await make_radio(server, profile=HamlibProfile.SDROXIDE)
    await radio.set_mode(Vfo.CURRENT, Mode.DATA)
    assert server.received[2:] == [b"+M PKTUSB 3000\n"]


@pytest.mark.parametrize("profile", [HamlibProfile.SDRPP, HamlibProfile.GQRX])
async def test_receiver_profiles_send_three_token_mode(make_server, make_radio, profile):
    server = await make_server(chk_vfo=1)
    server.replies["M FM 15000"] = OK
    radio = await make_radio(server, profile=profile)
    await radio.set_mode(Vfo.MAIN, Mode.FM)
    assert server.received[2:] == [b"+M FM 15000\n"]


@pytest.mark.parametrize("profile", [HamlibProfile.SDRPP, HamlibProfile.GQRX])
@pytest.mark.parametrize("mode", [Mode.DATA, Mode.CWR])
async def test_receiver_profiles_reject_unlisted_modes_without_write(
    server, make_radio, profile, mode
):
    radio = await make_radio(server, profile=profile)
    with pytest.raises(CommandRejected, match="not supported by the"):
        await radio.set_mode(Vfo.CURRENT, mode)
    assert server.received == CONNECT


@pytest.mark.parametrize(
    ("name", "mode"),
    [
        ("USB", Mode.USB),
        ("LSB", Mode.LSB),
        ("CW", Mode.CW),
        ("CWR", Mode.CWR),
        ("FM", Mode.FM),
        ("AM", Mode.AM),
        ("PKTUSB", Mode.DATA),
        ("PKTLSB", Mode.DATA),
        ("PKTFM", Mode.DATA),
    ],
)
async def test_get_mode_maps_names_back(server, make_radio, name, mode):
    server.replies["m"] = f"get_mode:\nMode: {name}\nPassband: 2400\nRPRT 0\n"
    radio = await make_radio(server)
    assert await radio.get_mode(Vfo.CURRENT) is mode


async def test_get_mode_with_vfo_token(make_server, make_radio):
    server = await make_server(chk_vfo=1)
    server.replies["m Sub"] = "get_mode: Sub\nMode: USB\nPassband: 2400\nRPRT 0\n"
    radio = await make_radio(server)
    assert await radio.get_mode(Vfo.SUB) is Mode.USB
    assert server.received[2:] == [b"+m Sub\n"]


async def test_unknown_mode_name_is_rejected(server, make_radio):
    server.replies["m"] = "get_mode:\nMode: WFM_ST\nPassband: 160000\nRPRT 0\n"
    radio = await make_radio(server)
    with pytest.raises(CommandRejected, match="WFM_ST"):
        await radio.get_mode(Vfo.CURRENT)
    assert radio.health().state is DeviceState.CONNECTED


async def test_mode_reply_without_mode_is_link_fault(server, make_radio):
    server.replies["m"] = "get_mode:\nRPRT 0\n"
    radio = await make_radio(server)
    with pytest.raises(OSError, match="rig: malformed mode reply"):
        await radio.get_mode(Vfo.CURRENT)


@pytest.mark.parametrize(("on", "wire"), [(True, b"+T 1\n"), (False, b"+T 0\n")])
async def test_set_ptt(server, make_radio, on, wire):
    server.replies[wire.decode().strip().removeprefix("+")] = OK
    radio = await make_radio(server)
    await radio.set_ptt(on)
    assert server.received[2:] == [wire]


async def test_set_ptt_with_vfo_token(make_server, make_radio):
    server = await make_server(chk_vfo=1)
    server.replies["T currVFO 1"] = OK
    radio = await make_radio(server)
    await radio.set_ptt(True)
    assert server.received[2:] == [b"+T currVFO 1\n"]


async def test_sdroxide_keys_ptt(server, make_radio):
    server.replies["T 1"] = OK
    radio = await make_radio(server, profile=HamlibProfile.SDROXIDE)
    await radio.set_ptt(True)
    assert server.received[2:] == [b"+T 1\n"]


@pytest.mark.parametrize("profile", [HamlibProfile.SDRPP, HamlibProfile.GQRX])
async def test_receiver_profiles_refuse_ptt_and_subtone(server, make_radio, profile):
    radio = await make_radio(server, profile=profile)
    with pytest.raises(NotImplementedError):
        await radio.set_ptt(True)
    with pytest.raises(NotImplementedError):
        await radio.set_subtone(67.0)
    assert server.received == CONNECT


async def test_sdroxide_refuses_subtone(server, make_radio):
    radio = await make_radio(server, profile=HamlibProfile.SDROXIDE)
    with pytest.raises(NotImplementedError):
        await radio.set_subtone(67.0)
    assert server.received == CONNECT


@pytest.mark.parametrize(
    ("hz", "wire"), [(67.0, b"+C 670\n"), (88.5, b"+C 885\n"), (None, b"+C 0\n")]
)
async def test_set_subtone_in_tenths_or_clear(server, make_radio, hz, wire):
    server.replies[wire.decode().strip().removeprefix("+")] = OK
    radio = await make_radio(server)
    await radio.set_subtone(hz)
    assert server.received[2:] == [wire]


async def test_set_subtone_with_vfo_token(make_server, make_radio):
    server = await make_server(chk_vfo=1)
    server.replies["C currVFO 670"] = OK
    radio = await make_radio(server)
    await radio.set_subtone(67.0)
    assert server.received[2:] == [b"+C currVFO 670\n"]


def assignment(*roles: Role) -> RoleAssignment:
    vfos = {Role.UPLINK: Vfo.MAIN, Role.DOWNLINK: Vfo.SUB}
    return RoleAssignment(roles=list(roles), vfos={role: vfos[role] for role in roles})


@pytest.mark.parametrize(
    ("roles", "wire"),
    [
        ((Role.UPLINK, Role.DOWNLINK), b"+U SATMODE 1\n"),
        ((Role.UPLINK,), b"+U SATMODE 0\n"),
        ((Role.DOWNLINK,), b"+U SATMODE 0\n"),
    ],
)
async def test_configure_sets_sat_mode_by_roles(server, make_radio, roles, wire):
    server.replies[wire.decode().strip().removeprefix("+")] = OK
    radio = await make_radio(server)
    await radio.configure(assignment(*roles))
    assert server.received[2:] == [wire]


async def test_configure_sat_mode_with_vfo_token(make_server, make_radio):
    server = await make_server(chk_vfo=1)
    server.replies["U currVFO SATMODE 1"] = OK
    radio = await make_radio(server)
    await radio.configure(assignment(Role.UPLINK, Role.DOWNLINK))
    assert server.received[2:] == [b"+U currVFO SATMODE 1\n"]


@pytest.mark.parametrize("code", [-11, -4])
async def test_configure_ignores_unsupported_sat_mode(server, make_radio, code):
    server.replies["U SATMODE 1"] = f"set_func: SATMODE 1\nRPRT {code}\n"
    radio = await make_radio(server)
    await radio.configure(assignment(Role.UPLINK, Role.DOWNLINK))
    assert radio.health().state is DeviceState.CONNECTED


async def test_configure_propagates_refused_sat_mode(server, make_radio):
    server.replies["U SATMODE 1"] = "RPRT -1\n"
    radio = await make_radio(server)
    with pytest.raises(CommandRejected):
        await radio.configure(assignment(Role.UPLINK, Role.DOWNLINK))


@pytest.mark.parametrize(
    "profile", [HamlibProfile.SDRPP, HamlibProfile.GQRX, HamlibProfile.SDROXIDE]
)
async def test_profiles_without_sat_mode_configure_silently(server, make_radio, profile):
    radio = await make_radio(server, profile=profile)
    await radio.configure(assignment(Role.DOWNLINK))
    assert server.received == CONNECT


async def test_refused_command_keeps_connection_healthy(server, make_radio):
    server.replies["F 145800000"] = "RPRT -1\n"
    radio = await make_radio(server)
    with pytest.raises(CommandRejected):
        await radio.set_frequency(Vfo.CURRENT, 145_800_000)
    assert radio.health().state is DeviceState.CONNECTED


async def test_eof_before_rprt_faults(server, make_radio):
    radio = await make_radio(server)
    server.close_without_rprt = True
    with pytest.raises(ConnectionError):
        await radio.get_frequency(Vfo.CURRENT)
    assert radio.health().state is DeviceState.FAULTED


async def test_silent_peer_raises_timeout_within_timeout(server, make_radio):
    radio = await make_radio(server, timeout_s=0.05)
    server.silent = True
    loop = asyncio.get_running_loop()
    started = loop.time()
    with pytest.raises(TimeoutError):
        await radio.get_frequency(Vfo.CURRENT)
    assert loop.time() - started < 0.5
    assert radio.health().state is DeviceState.FAULTED


async def test_close_reports_disconnected(server, make_radio):
    radio = await make_radio(server)
    await radio.close()
    assert radio.health().state is DeviceState.DISCONNECTED


async def test_calls_before_connect_raise(server):
    radio = HamlibNetRadio("rig", HamlibNetSettings(port=server.port))
    with pytest.raises(ConnectionError):
        await radio.get_frequency(Vfo.CURRENT)


def test_entry_point_registered():
    points = {ep.name: ep.value for ep in entry_points(group="stams.radios")}
    assert points["hamlib_net"] == "stams.drivers.hamlib_net:HamlibNetRadio"
