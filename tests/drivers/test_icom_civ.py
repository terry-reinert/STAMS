"""Tests for the icom_civ radio driver, against a byte-exact fake CI-V rig on loopback."""

import logging
import time
from collections.abc import Callable
from importlib.metadata import entry_points

import pytest
from pydantic import ValidationError

from stams.drivers.errors import CommandRejected
from stams.drivers.health import DeviceState
from stams.drivers.icom_civ import CivModel, IcomCivRadio, IcomCivSettings
from stams.drivers.radio import FrequencyRange, Mode, Radio, Role, RoleAssignment, Vfo
from tests.drivers.fakes import FakeCivRig


def frames(*hex_frames: str) -> list[bytes]:
    return [bytes.fromhex(f) for f in hex_frames]


ID_9100 = "FEFE7CE01900FD"
ID_7410 = "FEFE80E01900FD"
OK_9100 = bytes.fromhex("FEFEE07CFBFD")
NG_9100 = bytes.fromhex("FEFEE07CFAFD")
TRANSCEIVE = bytes.fromhex("FEFE007C000000804501FD")
SUB_SET_145850 = frames("FEFE7CE007D1FD", "FEFE7CE0050000854501FD", "FEFE7CE007D0FD")
READ_FREQ = bytes.fromhex("FEFE7CE003FD")
READ_MODE = bytes.fromhex("FEFE7CE004FD")


class FakeClock:
    """A monotonic clock that moves only when the test advances it."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
async def make_rig():
    rigs: list[FakeCivRig] = []

    async def make(address: int = 0x7C, **kwargs) -> FakeCivRig:
        rig = FakeCivRig(address, **kwargs)
        await rig.start()
        rigs.append(rig)
        return rig

    yield make
    for rig in rigs:
        await rig.stop()


@pytest.fixture
async def rig(make_rig):
    return await make_rig()


@pytest.fixture
async def make_radio():
    radios: list[IcomCivRadio] = []

    async def make(
        rig: FakeCivRig,
        *,
        connect: bool = True,
        timeout_s: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
        **overrides,
    ) -> IcomCivRadio:
        settings = IcomCivSettings(port=rig.url, timeout_s=timeout_s, **overrides)
        radio = IcomCivRadio("rig", settings, clock=clock)
        radios.append(radio)
        if connect:
            await radio.connect()
            rig.received.clear()
        return radio

    yield make
    for radio in radios:
        await radio.close()


def test_satisfies_protocol():
    assert isinstance(IcomCivRadio("rig", IcomCivSettings(port="/dev/null")), Radio)


def test_rejects_wrong_settings_type():
    with pytest.raises(TypeError):
        IcomCivRadio("rig", object())  # ty: ignore[invalid-argument-type]


def test_entry_point_registered():
    points = {ep.name: ep.value for ep in entry_points(group="stams.radios")}
    assert points["icom_civ"] == "stams.drivers.icom_civ:IcomCivRadio"


def test_settings_defaults():
    settings = IcomCivSettings(port="/dev/ttyUSB0")
    assert settings.baudrate == 19200
    assert settings.model is CivModel.IC9100
    assert settings.timeout_s == 0.5
    assert settings.filter == 1


@pytest.mark.parametrize(
    ("model", "address", "expected"),
    [
        (CivModel.IC9100, None, 0x7C),
        (CivModel.IC7410, None, 0x80),
        (CivModel.GENERIC, None, 0x7C),
        (CivModel.IC7410, 0x5E, 0x5E),
    ],
)
def test_resolved_address(model, address, expected):
    settings = IcomCivSettings(port="/dev/ttyUSB0", model=model, address=address)
    assert settings.resolved_address == expected


@pytest.mark.parametrize("field", [{"address": 0xE0}, {"filter": 4}, {"timeout_s": 0}])
def test_settings_reject_bad_values(field):
    with pytest.raises(ValidationError):
        IcomCivSettings(port="/dev/ttyUSB0", **field)


def mhz(low: float, high: float) -> FrequencyRange:
    return FrequencyRange(low_hz=round(low * 1e6), high_hz=round(high * 1e6))


def test_ic9100_capabilities():
    caps = IcomCivRadio("rig", IcomCivSettings(port="/dev/null")).capabilities
    assert (caps.full_duplex, caps.sat_mode, caps.ptt, caps.vfo_readback, caps.subtone) == (
        True,
        True,
        True,
        True,
        True,
    )
    bands = [mhz(1.8, 54), mhz(144, 148), mhz(430, 450)]
    assert caps.coverage == {Role.UPLINK: bands, Role.DOWNLINK: bands}
    assert set(caps.modes) == set(Mode)


@pytest.mark.parametrize(
    ("model", "band", "modes", "subtone"),
    [
        (CivModel.IC7410, mhz(1.8, 54), set(Mode), True),
        (CivModel.GENERIC, mhz(0.1, 60), set(Mode) - {Mode.DATA}, False),
    ],
)
def test_hf_capabilities(model, band, modes, subtone):
    caps = IcomCivRadio("rig", IcomCivSettings(port="/dev/null", model=model)).capabilities
    assert (caps.full_duplex, caps.sat_mode, caps.ptt, caps.vfo_readback, caps.subtone) == (
        False,
        False,
        True,
        True,
        subtone,
    )
    assert caps.coverage == {Role.UPLINK: [band], Role.DOWNLINK: [band]}
    assert set(caps.modes) == modes


async def test_connect_reads_the_id_and_close_is_idempotent(rig, make_radio):
    radio = await make_radio(rig, connect=False)
    await radio.connect()
    assert rig.received == frames(ID_9100)
    assert radio.health().state is DeviceState.CONNECTED
    await radio.close()
    await radio.close()
    assert radio.health().state is DeviceState.DISCONNECTED


async def test_connect_with_a_mismatched_id_fails_naming_both_addresses(make_rig, make_radio):
    rig = await make_rig(replies={bytes.fromhex(ID_9100): bytes.fromhex("FEFEE07C190080FD")})
    radio = await make_radio(rig, connect=False)
    with pytest.raises(OSError, match=r"0x80.*0x7C"):
        await radio.connect()
    assert radio.health().state is DeviceState.FAULTED


async def test_connect_to_a_silent_rig_times_out(rig, make_radio):
    rig.silent = True
    # A silent rig is waited out in real time, so this limit stays short.
    radio = await make_radio(rig, connect=False, timeout_s=0.05)
    with pytest.raises(TimeoutError, match="no reply"):
        await radio.connect()
    assert radio.health().state is DeviceState.FAULTED


async def test_connect_to_a_missing_port_raises_oserror(make_radio, rig):
    url = rig.url
    await rig.stop()
    settings = IcomCivSettings(port=url, timeout_s=5.0)
    radio = IcomCivRadio("rig", settings)
    with pytest.raises(OSError):
        await radio.connect()
    assert radio.health().state is DeviceState.FAULTED


async def test_ic9100_set_frequency_on_sub_selects_sub_then_returns_to_main(rig, make_radio):
    radio = await make_radio(rig)
    await radio.set_frequency(Vfo.SUB, 145_850_000)
    assert rig.received == SUB_SET_145850
    assert radio.health().last_value == "sub=145850000"


@pytest.mark.parametrize("vfo", [Vfo.MAIN, Vfo.A, Vfo.B, Vfo.CURRENT])
async def test_ic9100_other_vfos_resolve_to_main(rig, make_radio, vfo):
    radio = await make_radio(rig)
    await radio.set_frequency(vfo, 435_000_000)
    assert rig.received == frames("FEFE7CE007D0FD", "FEFE7CE0050000003504FD")
    assert radio.health().last_value == "main=435000000"


async def test_ng_reply_is_command_rejected_and_stays_connected(make_rig, make_radio):
    set_main = bytes.fromhex("FEFE7CE0050000003504FD")
    rig = await make_rig(replies={set_main: NG_9100})
    radio = await make_radio(rig)
    with pytest.raises(CommandRejected, match="refused"):
        await radio.set_frequency(Vfo.MAIN, 435_000_000)
    assert radio.health().state is DeviceState.CONNECTED


async def test_ng_on_sub_still_returns_to_main(make_rig, make_radio):
    rig = await make_rig(replies={SUB_SET_145850[1]: NG_9100})
    radio = await make_radio(rig)
    with pytest.raises(CommandRejected):
        await radio.set_frequency(Vfo.SUB, 145_850_000)
    assert rig.received == SUB_SET_145850


async def test_transceive_broadcasts_before_the_reply_are_skipped(make_rig, make_radio, caplog):
    rig = await make_rig(transceive=[TRANSCEIVE])
    radio = await make_radio(rig)
    with caplog.at_level(logging.DEBUG, logger="stams.drivers.icom_civ"):
        await radio.set_frequency(Vfo.SUB, 145_850_000)
    assert rig.received == SUB_SET_145850
    assert "skipping" in caplog.text


async def test_echoed_requests_are_skipped(rig, make_radio):
    rig.echo = True
    radio = await make_radio(rig)
    await radio.set_frequency(Vfo.SUB, 145_850_000)
    assert rig.received == SUB_SET_145850


async def test_reply_to_another_command_or_from_another_rig_is_skipped(make_rig, make_radio):
    other_command = bytes.fromhex("FEFEE07C040501FD")
    other_rig = bytes.fromhex("FEFEE080030000003504FD")
    reply = bytes.fromhex("FEFEE07C030000804501FD")
    rig = await make_rig(replies={READ_FREQ: other_command + other_rig + reply})
    radio = await make_radio(rig)
    assert await radio.get_frequency(Vfo.MAIN) == 145_800_000
    assert rig.received == [bytes.fromhex("FEFE7CE007D0FD"), READ_FREQ]


async def test_get_frequency_reads_and_records(make_rig, make_radio):
    rig = await make_rig(replies={READ_FREQ: bytes.fromhex("FEFEE07C030000854501FD")})
    radio = await make_radio(rig)
    assert await radio.get_frequency(Vfo.SUB) == 145_850_000
    assert rig.received == frames("FEFE7CE007D1FD", "FEFE7CE003FD", "FEFE7CE007D0FD")
    assert radio.health().last_value == "sub=145850000"


async def test_get_frequency_with_a_malformed_reply_is_a_link_fault(make_rig, make_radio):
    rig = await make_rig(replies={READ_FREQ: bytes.fromhex("FEFEE07C0300008045FD")})
    radio = await make_radio(rig)
    with pytest.raises(OSError, match="malformed"):
        await radio.get_frequency(Vfo.MAIN)
    assert radio.health().state is DeviceState.FAULTED


async def test_get_frequency_answered_ok_without_a_value_is_a_link_fault(make_rig, make_radio):
    rig = await make_rig(replies={READ_FREQ: OK_9100})
    radio = await make_radio(rig)
    with pytest.raises(OSError, match="malformed"):
        await radio.get_frequency(Vfo.MAIN)


async def test_ic7410_uses_vfo_a_and_b(make_rig, make_radio):
    rig = await make_rig(0x80)
    radio = await make_radio(rig, model=CivModel.IC7410)
    await radio.set_frequency(Vfo.SUB, 28_400_000)
    await radio.set_frequency(Vfo.MAIN, 28_410_000)
    await radio.set_frequency(Vfo.CURRENT, 28_420_000)
    assert rig.received == frames(
        "FEFE80E00701FD",
        "FEFE80E0050000402800FD",
        "FEFE80E00700FD",
        "FEFE80E0050000412800FD",
        "FEFE80E00700FD",
        "FEFE80E0050000422800FD",
    )
    assert radio.health().last_value == "a=28420000 b=28400000"


async def test_ic7410_connect_checks_its_own_address(make_rig, make_radio):
    rig = await make_rig(0x80)
    radio = await make_radio(rig, connect=False, model=CivModel.IC7410)
    await radio.connect()
    assert rig.received == frames(ID_7410)


@pytest.mark.parametrize(
    ("vfo", "hz"), [(Vfo.MAIN, 200_000_000), (Vfo.SUB, 1_000_000), (Vfo.MAIN, 54_000_001)]
)
async def test_ic9100_out_of_coverage_is_rejected_before_any_write(rig, make_radio, vfo, hz):
    radio = await make_radio(rig)
    with pytest.raises(CommandRejected, match="coverage"):
        await radio.set_frequency(vfo, hz)
    assert rig.received == []


async def test_ic7410_rejects_two_metres_before_any_write(make_rig, make_radio):
    rig = await make_rig(0x80)
    radio = await make_radio(rig, model=CivModel.IC7410)
    with pytest.raises(CommandRejected, match="coverage"):
        await radio.set_frequency(Vfo.A, 145_800_000)
    assert rig.received == []


async def test_set_mode_data_sets_usb_then_the_data_flag(rig, make_radio):
    radio = await make_radio(rig)
    await radio.set_mode(Vfo.MAIN, Mode.DATA)
    assert rig.received == frames("FEFE7CE007D0FD", "FEFE7CE0060101FD", "FEFE7CE01A0601FD")


async def test_set_mode_on_sub_clears_the_data_flag_and_uses_the_filter(rig, make_radio):
    radio = await make_radio(rig, filter=2)
    await radio.set_mode(Vfo.SUB, Mode.FM)
    assert rig.received == frames(
        "FEFE7CE007D1FD", "FEFE7CE0060502FD", "FEFE7CE01A0600FD", "FEFE7CE007D0FD"
    )


async def test_ic7410_set_mode_data_sends_the_data_flag(make_rig, make_radio):
    rig = await make_rig(0x80)
    radio = await make_radio(rig, model=CivModel.IC7410)
    await radio.set_mode(Vfo.A, Mode.DATA)
    assert rig.received == frames("FEFE80E00700FD", "FEFE80E0060101FD", "FEFE80E01A0601FD")


async def test_generic_set_mode_sends_no_data_flag(rig, make_radio):
    radio = await make_radio(rig, model=CivModel.GENERIC)
    await radio.set_mode(Vfo.A, Mode.USB)
    await radio.set_mode(Vfo.B, Mode.LSB)
    assert rig.received == frames(
        "FEFE7CE00700FD", "FEFE7CE0060101FD", "FEFE7CE00701FD", "FEFE7CE0060001FD"
    )


async def test_generic_rejects_data_mode_before_any_write(rig, make_radio):
    radio = await make_radio(rig, model=CivModel.GENERIC)
    with pytest.raises(CommandRejected, match="DATA"):
        await radio.set_mode(Vfo.A, Mode.DATA)
    assert rig.received == []


async def test_every_main_read_selects_main_first(make_rig, make_radio):
    rig = await make_rig(replies={READ_FREQ: bytes.fromhex("FEFEE07C030000804501FD")})
    radio = await make_radio(rig)
    await radio.get_frequency(Vfo.MAIN)
    await radio.get_frequency(Vfo.MAIN)
    select_main = bytes.fromhex("FEFE7CE007D0FD")
    assert rig.received == [select_main, READ_FREQ, select_main, READ_FREQ]
    rig.received.clear()
    await radio.get_frequency(Vfo.SUB)
    assert rig.received == frames("FEFE7CE007D1FD", "FEFE7CE003FD", "FEFE7CE007D0FD")


async def test_main_after_sub_selects_main_again(rig, make_radio):
    radio = await make_radio(rig)
    await radio.set_frequency(Vfo.SUB, 145_850_000)
    await radio.set_frequency(Vfo.MAIN, 435_000_000)
    assert rig.received == [
        *SUB_SET_145850,
        *frames("FEFE7CE007D0FD", "FEFE7CE0050000003504FD"),
    ]


@pytest.mark.parametrize(
    ("reply", "mode"), [("FEFEE07C040501FD", Mode.FM), ("FEFEE07C040101FD", Mode.USB)]
)
async def test_get_mode_maps_the_mode_byte(make_rig, make_radio, reply, mode):
    rig = await make_rig(replies={READ_MODE: bytes.fromhex(reply)})
    radio = await make_radio(rig)
    assert await radio.get_mode(Vfo.MAIN) is mode
    assert rig.received == [bytes.fromhex("FEFE7CE007D0FD"), READ_MODE]


async def test_get_mode_with_an_unknown_mode_byte_is_rejected(make_rig, make_radio):
    rig = await make_rig(replies={READ_MODE: bytes.fromhex("FEFEE07C040401FD")})
    radio = await make_radio(rig)
    with pytest.raises(CommandRejected, match="0x04"):
        await radio.get_mode(Vfo.MAIN)


async def test_get_mode_with_no_mode_byte_is_a_link_fault(make_rig, make_radio):
    rig = await make_rig(replies={READ_MODE: bytes.fromhex("FEFEE07C04FD")})
    radio = await make_radio(rig)
    with pytest.raises(OSError, match="malformed"):
        await radio.get_mode(Vfo.MAIN)
    assert radio.health().state is DeviceState.FAULTED


@pytest.mark.parametrize(("on", "frame"), [(True, "FEFE7CE01C0001FD"), (False, "FEFE7CE01C0000FD")])
async def test_set_ptt(rig, make_radio, on, frame):
    radio = await make_radio(rig)
    await radio.set_ptt(on)
    assert rig.received == frames(frame)


@pytest.mark.parametrize(
    ("hz", "frame"),
    [
        (67.0, "FEFE7CE01B00000670FD"),
        (88.5, "FEFE7CE01B00000885FD"),
        (254.1, "FEFE7CE01B00002541FD"),
    ],
)
async def test_set_subtone_sends_tenths_of_hertz_in_bcd(rig, make_radio, hz, frame):
    radio = await make_radio(rig)
    await radio.set_subtone(hz)
    assert rig.received == frames("FEFE7CE007D0FD", frame, "FEFE7CE0164201FD")


BOTH = RoleAssignment(
    roles=[Role.UPLINK, Role.DOWNLINK], vfos={Role.DOWNLINK: Vfo.MAIN, Role.UPLINK: Vfo.SUB}
)
UPLINK_ONLY = RoleAssignment(roles=[Role.UPLINK], vfos={Role.UPLINK: Vfo.CURRENT})


async def test_ic9100_both_roles_tone_goes_on_sub(rig, make_radio):
    radio = await make_radio(rig)
    await radio.configure(BOTH)
    rig.received.clear()
    await radio.set_subtone(67.0)
    await radio.set_subtone(None)
    assert rig.received == frames(
        "FEFE7CE007D1FD",
        "FEFE7CE01B00000670FD",
        "FEFE7CE0164201FD",
        "FEFE7CE007D0FD",
        "FEFE7CE007D1FD",
        "FEFE7CE0164200FD",
        "FEFE7CE007D0FD",
    )


async def test_ic9100_single_role_tone_goes_on_main(rig, make_radio):
    radio = await make_radio(rig)
    await radio.configure(UPLINK_ONLY)
    rig.received.clear()
    await radio.set_subtone(88.5)
    await radio.set_subtone(None)
    assert rig.received == frames(
        "FEFE7CE007D0FD",
        "FEFE7CE01B00000885FD",
        "FEFE7CE0164201FD",
        "FEFE7CE007D0FD",
        "FEFE7CE0164200FD",
    )


async def test_ic7410_uplink_on_b_gets_the_tone(make_rig, make_radio):
    rig = await make_rig(0x80)
    radio = await make_radio(rig, model=CivModel.IC7410)
    await radio.configure(RoleAssignment(roles=[Role.UPLINK], vfos={Role.UPLINK: Vfo.B}))
    await radio.set_subtone(67.0)
    await radio.set_subtone(None)
    assert rig.received == frames(
        "FEFE80E00701FD",
        "FEFE80E01B00000670FD",
        "FEFE80E0164201FD",
        "FEFE80E00701FD",
        "FEFE80E0164200FD",
    )


@pytest.mark.parametrize("hz", [66.9, 254.2, -1.0])
async def test_subtone_outside_ctcss_is_rejected_before_any_write(rig, make_radio, hz):
    radio = await make_radio(rig)
    with pytest.raises(CommandRejected, match="CTCSS"):
        await radio.set_subtone(hz)
    assert rig.received == []


@pytest.mark.parametrize(
    ("roles", "frame"),
    [
        ([Role.UPLINK, Role.DOWNLINK], "FEFE7CE0165A01FD"),
        ([Role.DOWNLINK], "FEFE7CE0165A00FD"),
        ([Role.UPLINK], "FEFE7CE0165A00FD"),
    ],
)
async def test_ic9100_configure_sets_satellite_mode(rig, make_radio, roles, frame):
    radio = await make_radio(rig)
    vfos = dict.fromkeys(roles, Vfo.CURRENT)
    await radio.configure(RoleAssignment(roles=roles, vfos=vfos))
    assert rig.received == frames(frame)


@pytest.mark.parametrize("model", [CivModel.IC7410, CivModel.GENERIC])
async def test_models_without_satellite_mode_configure_silently(make_rig, make_radio, model):
    rig = await make_rig(0x80 if model is CivModel.IC7410 else 0x7C)
    radio = await make_radio(rig, model=model)
    for roles in ([Role.UPLINK], [Role.UPLINK, Role.DOWNLINK]):
        await radio.configure(RoleAssignment(roles=roles, vfos=dict.fromkeys(roles, Vfo.CURRENT)))
    assert rig.received == []
    assert radio.health().state is DeviceState.CONNECTED


@pytest.mark.parametrize("hz", [67.0, None])
async def test_generic_has_no_subtone(rig, make_radio, hz):
    radio = await make_radio(rig, model=CivModel.GENERIC)
    with pytest.raises(NotImplementedError):
        await radio.set_subtone(hz)
    assert rig.received == []


async def test_endless_transceive_without_a_reply_times_out_within_the_limit(make_rig, make_radio):
    clock = FakeClock()
    rig = await make_rig(transceive=[TRANSCEIVE])
    radio = await make_radio(rig, timeout_s=1.0, clock=clock)
    rig.stream_transceive = True
    rig.on_stream_frame = lambda: clock.advance(0.1)
    with pytest.raises(TimeoutError, match="no reply"):
        await radio.set_ptt(False)
    assert clock.now >= 1.0
    assert radio.health().state is DeviceState.FAULTED


async def test_silent_rig_after_connect_times_out_and_faults(rig, make_radio):
    # A silent rig is waited out in real time, so this limit stays short.
    radio = await make_radio(rig, timeout_s=0.05)
    rig.silent = True
    with pytest.raises(TimeoutError, match="no reply"):
        await radio.set_ptt(False)
    assert radio.health().state is DeviceState.FAULTED


def sub_readback(hz_bcd: str) -> dict[bytes, bytes]:
    return {READ_FREQ: bytes.fromhex(f"FEFEE07C03{hz_bcd}FD")}


async def test_ic9100_warns_once_when_sub_moves_away_from_the_value_set(
    make_rig, make_radio, caplog
):
    rig = await make_rig(replies=sub_readback("0020003504"))
    radio = await make_radio(rig)
    await radio.set_frequency(Vfo.SUB, 435_000_000)
    with caplog.at_level(logging.WARNING, logger="stams.drivers.icom_civ"):
        assert await radio.get_frequency(Vfo.SUB) == 435_002_000
        await radio.get_frequency(Vfo.SUB)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "tracking" in warnings[0].getMessage()
    caplog.clear()
    await radio.connect()
    await radio.set_frequency(Vfo.SUB, 435_000_000)
    with caplog.at_level(logging.WARNING, logger="stams.drivers.icom_civ"):
        await radio.get_frequency(Vfo.SUB)
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1


async def test_no_sub_warning_within_one_kilohertz_or_on_main(make_rig, make_radio, caplog):
    rig = await make_rig(replies=sub_readback("0010003504"))
    radio = await make_radio(rig)
    await radio.set_frequency(Vfo.SUB, 435_000_000)
    await radio.set_frequency(Vfo.MAIN, 145_000_000)
    with caplog.at_level(logging.WARNING, logger="stams.drivers.icom_civ"):
        assert await radio.get_frequency(Vfo.SUB) == 435_001_000
        await radio.get_frequency(Vfo.MAIN)
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]


async def test_no_sub_warning_before_stams_sets_sub(make_rig, make_radio, caplog):
    rig = await make_rig(replies=sub_readback("0020003504"))
    radio = await make_radio(rig)
    with caplog.at_level(logging.WARNING, logger="stams.drivers.icom_civ"):
        await radio.get_frequency(Vfo.SUB)
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]


async def test_ic7410_never_warns_about_vfo_b(make_rig, make_radio, caplog):
    rig = await make_rig(
        0x80, replies={bytes.fromhex("FEFE80E003FD"): bytes.fromhex("FEFEE080030000002800FD")}
    )
    radio = await make_radio(rig, model=CivModel.IC7410)
    await radio.set_frequency(Vfo.B, 28_400_000)
    with caplog.at_level(logging.WARNING, logger="stams.drivers.icom_civ"):
        assert await radio.get_frequency(Vfo.B) == 28_000_000
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]


def test_health_before_connect_is_disconnected():
    radio = IcomCivRadio("rig", IcomCivSettings(port="/dev/null"))
    assert radio.health().state is DeviceState.DISCONNECTED


@pytest.mark.parametrize("model", list(CivModel))
async def test_icom_civ_has_no_recorder(rig, make_radio, model):
    radio = IcomCivRadio("rig", IcomCivSettings(port="/dev/null", model=model))
    assert not radio.capabilities.recording
    with pytest.raises(NotImplementedError, match="recording not supported"):
        await radio.set_recording(True)
