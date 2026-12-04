"""Pure frame arithmetic: satellite-frame transponder mapping and Doppler scaling.

Range rate is positive when the satellite recedes. An approaching satellite raises
the frequency a ground receiver sees, so the radio is tuned above the satellite-frame
downlink and transmits below the satellite-frame uplink.
"""

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Self

from stams.catalog.models import Transponder
from stams.drivers.radio import Mode
from stams.predict.propagate import SPEED_OF_LIGHT_M_S

_TOKEN_SPLIT = re.compile(r"[/,\s]+")

_MODE_TABLE: dict[str, Mode] = {
    "FM": Mode.FM,
    "NFM": Mode.FM,
    "WFM": Mode.FM,
    "AM": Mode.AM,
    "CW": Mode.CW,
    "USB": Mode.USB,
    "LSB": Mode.LSB,
    **dict.fromkeys(
        ("BPSK", "GMSK", "AFSK", "FSK", "GFSK", "MSK", "PKT", "PSK", "DATA", "APRS", "LORA"),
        Mode.DATA,
    ),
}


class Side(StrEnum):
    """Which end of the link a mode applies to."""

    UPLINK = "uplink"
    DOWNLINK = "downlink"


@dataclass(frozen=True)
class Passband:
    """Centre frequencies of a transponder in the satellite frame.

    Attributes:
        up_center_hz: Uplink centre in hertz, None for a beacon or receive-only record.
        down_center_hz: Downlink centre in hertz.
        inverting: True when the passband is spectrum-inverted.
    """

    up_center_hz: int | None
    down_center_hz: int
    inverting: bool

    @classmethod
    def from_transponder(cls, t: Transponder) -> Self:
        """Build a passband from a catalog record.

        Args:
            t: Transponder record.

        Returns:
            The record's centres and inversion flag.

        Raises:
            ValueError: If the record has no downlink frequency.
        """
        down = t.downlink_center_hz
        if down is None:
            msg = f"transponder {t.uuid} has no downlink frequency"
            raise ValueError(msg)
        return cls(t.uplink_center_hz, down, t.inverting)

    def uplink_for(self, f_down_sat: int) -> int | None:
        """Return the satellite-frame uplink that pairs with a downlink frequency.

        Args:
            f_down_sat: Satellite-frame downlink in hertz.

        Returns:
            The paired uplink in hertz, or None when the record has no uplink.
        """
        if self.up_center_hz is None:
            return None
        offset = f_down_sat - self.down_center_hz
        return self.up_center_hz - offset if self.inverting else self.up_center_hz + offset

    def downlink_for(self, f_up_sat: int) -> int:
        """Return the satellite-frame downlink that pairs with an uplink frequency.

        Args:
            f_up_sat: Satellite-frame uplink in hertz.

        Returns:
            The paired downlink in hertz.

        Raises:
            ValueError: If the record has no uplink.
        """
        if self.up_center_hz is None:
            msg = "passband has no uplink to map to a downlink"
            raise ValueError(msg)
        offset = f_up_sat - self.up_center_hz
        return self.down_center_hz - offset if self.inverting else self.down_center_hz + offset


def doppler_factor(range_rate_m_s: float) -> float:
    """Return the ratio of received to transmitted frequency.

    Args:
        range_rate_m_s: Range rate in metres per second, positive when receding.

    Returns:
        ``1 - range_rate / c``, above one while the satellite approaches.
    """
    return 1.0 - range_rate_m_s / SPEED_OF_LIGHT_M_S


def to_radio_downlink(f_sat_hz: int, range_rate_m_s: float) -> int:
    """Return the frequency a receiver must tune to hear a satellite-frame downlink."""
    return round(f_sat_hz * doppler_factor(range_rate_m_s))


def to_radio_uplink(f_sat_hz: int, range_rate_m_s: float) -> int:
    """Return the frequency a transmitter must use for the satellite to receive ``f_sat_hz``."""
    return round(f_sat_hz / doppler_factor(range_rate_m_s))


def from_radio_downlink(f_radio_hz: int, range_rate_m_s: float) -> int:
    """Return the satellite-frame downlink behind a receiver's tuned frequency."""
    return round(f_radio_hz / doppler_factor(range_rate_m_s))


def from_radio_uplink(f_radio_hz: int, range_rate_m_s: float) -> int:
    """Return the satellite-frame uplink a transmitted frequency arrives as."""
    return round(f_radio_hz * doppler_factor(range_rate_m_s))


def mode_for(text: str | None, side: Side, inverting: bool) -> Mode | None:
    """Map catalog mode text to a radio mode.

    The text is split on slashes, commas, and whitespace, and the first token found
    in the mode table wins. Tokens such as ``9k6`` match nothing and are skipped.
    Plain ``SSB`` is lower sideband on the uplink of an inverting transponder and
    upper sideband everywhere else.

    Args:
        text: Catalog mode text, possibly None.
        side: Which end of the link the mode is for.
        inverting: Whether the transponder is spectrum-inverted.

    Returns:
        The radio mode, or None when no token is recognised.
    """
    for token in _TOKEN_SPLIT.split((text or "").upper()):
        if token == "SSB":
            return Mode.LSB if inverting and side is Side.UPLINK else Mode.USB
        if token in _MODE_TABLE:
            return _MODE_TABLE[token]
    return None
