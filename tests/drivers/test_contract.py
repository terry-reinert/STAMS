"""Guards for the driver contract that plugin authors rely on."""

import builtins
import socket

import pytest

from stams.drivers.gs232 import Gs232Rotator, Gs232Settings
from stams.drivers.hamlib_net import HamlibNetRadio, HamlibNetSettings
from stams.drivers.hamlib_rot import HamlibRotator, HamlibRotSettings
from stams.drivers.icom_civ import IcomCivRadio, IcomCivSettings
from stams.drivers.radio import Radio
from stams.drivers.rotator import Rotator
from stams.drivers.sim_radio import SimRadio, SimRadioSettings
from stams.drivers.sim_rotator import SimRotator, SimRotatorSettings
from stams.telemetry.base import TelemetrySource
from stams.telemetry.kiss_tcp import KissTcpSettings, KissTcpSource
from stams.telemetry.sim import SimTelemetrySettings, SimTelemetrySource


@pytest.fixture
def forbid_io(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("I/O attempted during construction")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(builtins, "open", refuse)


def test_sim_radio_constructor_does_no_io(forbid_io):
    SimRadio("radio", SimRadioSettings())


def test_sim_rotator_constructor_does_no_io(forbid_io):
    SimRotator("rotator", SimRotatorSettings())


def test_hamlib_rotator_constructor_does_no_io(forbid_io):
    HamlibRotator("rotator", HamlibRotSettings())


def test_hamlib_net_radio_constructor_does_no_io(forbid_io):
    HamlibNetRadio("radio", HamlibNetSettings())


def test_icom_civ_radio_constructor_does_no_io(forbid_io):
    IcomCivRadio("radio", IcomCivSettings(port="/dev/ttyUSB0"))


def test_gs232_rotator_constructor_does_no_io(forbid_io):
    Gs232Rotator("rotator", Gs232Settings(port="/dev/ttyUSB0"))


def test_kiss_tcp_source_constructor_does_no_io(forbid_io):
    KissTcpSource("decoder", KissTcpSettings())


def test_sim_telemetry_source_constructor_does_no_io(forbid_io):
    SimTelemetrySource("decoder", SimTelemetrySettings())


_DRIVER_PHRASES = ["no I/O in __init__", "timeout", "CommandRejected", "health()"]
_SOURCE_PHRASES = ["no I/O in __init__", "timeout", "ConnectionError", "health()"]


@pytest.mark.parametrize(
    ("protocol", "phrase"),
    [(p, phrase) for p in (Radio, Rotator) for phrase in _DRIVER_PHRASES]
    + [(TelemetrySource, phrase) for phrase in _SOURCE_PHRASES],
)
def test_protocol_docstrings_state_contract(protocol, phrase):
    assert phrase in (protocol.__doc__ or "")
