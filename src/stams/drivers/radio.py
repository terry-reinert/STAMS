"""Radio-facing types shared by configuration and drivers."""

from enum import StrEnum
from typing import Self

from pydantic import BaseModel, model_validator


class Role(StrEnum):
    """Function a device performs in the station."""

    UPLINK = "uplink"
    DOWNLINK = "downlink"
    ROTATOR = "rotator"


class FrequencyRange(BaseModel):
    """Inclusive-low frequency span a device can tune.

    Attributes:
        low_hz: Lower bound in hertz.
        high_hz: Upper bound in hertz; must exceed ``low_hz``.
    """

    low_hz: int
    high_hz: int

    @model_validator(mode="after")
    def _low_below_high(self) -> Self:
        if self.low_hz >= self.high_hz:
            msg = f"low_hz ({self.low_hz}) must be less than high_hz ({self.high_hz})"
            raise ValueError(msg)
        return self
