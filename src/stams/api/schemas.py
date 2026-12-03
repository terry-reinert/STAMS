"""Response models for the HTTP API."""

from datetime import datetime
from typing import Any, Self

from pydantic import BaseModel

from stams.catalog.models import Satellite, Transponder
from stams.config import DeviceConfig, SatelliteConfig
from stams.drivers.health import DeviceHealth
from stams.drivers.radio import RadioCapabilities
from stams.drivers.rotator import RotatorCapabilities
from stams.errors import FieldError


class SatelliteOut(BaseModel):
    """A satellite with its merged transponders and operator configuration."""

    norad_id: int
    name: str
    enabled: bool
    trackable: bool
    epoch: datetime | None
    transponders: list[Transponder]
    config: SatelliteConfig

    @classmethod
    def from_satellite(cls, satellite: Satellite) -> Self:
        """Build the response from a catalog satellite."""
        elements = satellite.elements
        return cls(
            norad_id=satellite.norad_id,
            name=satellite.name,
            enabled=satellite.config.enabled,
            trackable=satellite.trackable,
            epoch=elements.epoch if elements else None,
            transponders=satellite.transponders,
            config=satellite.config,
        )


class DeviceOut(BaseModel):
    """A configured device with its connection health and driver capabilities."""

    config: DeviceConfig
    health: DeviceHealth
    capabilities: RadioCapabilities | RotatorCapabilities


class ErrorOut(BaseModel):
    """Error body, documented in OpenAPI.

    ``detail`` is a message, except for status 422, where it lists one ``FieldError`` per
    refused field, and for the 409 from ``GET /passes`` before the location is set, which
    lists one ``FieldError`` for ``location``.
    """

    detail: str | list[FieldError]


def error_responses(*codes: int) -> dict[int | str, dict[str, Any]]:
    """Return OpenAPI ``responses`` documenting ``ErrorOut`` for each status code."""
    return {code: {"model": ErrorOut} for code in codes}
