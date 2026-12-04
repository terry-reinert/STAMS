"""Conversion between the antenna frame and a rotator's device frame.

Operators and the tracker work in the antenna frame. A rotator's calibration offsets
are added on the way to the driver and subtracted from what the driver reports.
"""

from stams.config import DeviceConfig
from stams.drivers.rotator import AzEl


def to_device_frame(target: AzEl, config: DeviceConfig) -> AzEl:
    """Return an antenna-frame ``target`` as the position to send the rotator."""
    return AzEl(
        azimuth_deg=target.azimuth_deg + config.az_offset_deg,
        elevation_deg=target.elevation_deg + config.el_offset_deg,
    )


def to_antenna_frame(position: AzEl, config: DeviceConfig) -> AzEl:
    """Return a position the rotator reported in the antenna frame."""
    return AzEl(
        azimuth_deg=position.azimuth_deg - config.az_offset_deg,
        elevation_deg=position.elevation_deg - config.el_offset_deg,
    )
