"""Rotator control with calibration offsets, limit clamping, and a deadband."""

import logging

from stams.config import DeviceConfig, TrackerConfig, deadband_for
from stams.drivers.rotator import AzEl, Rotator, RotatorCapabilities
from stams.station.frame import to_antenna_frame, to_device_frame
from stams.station.supervisor import DeviceSupervisor

_log = logging.getLogger("stams.tracker")


class RotatorControl:
    """Commands one rotator in the antenna frame.

    Targets and readbacks are in the antenna frame; the configured offsets are added on
    the way out and subtracted on the way in.
    """

    def __init__(
        self, supervisor: DeviceSupervisor, config: DeviceConfig, tracker: TrackerConfig
    ) -> None:
        """Bind to a supervised rotator.

        Args:
            supervisor: Supervisor owning the rotator driver.
            config: Device configuration carrying the offsets.
            tracker: Tracker settings carrying the deadband.

        Raises:
            TypeError: The supervised device is not a rotator.
        """
        self._supervisor = supervisor
        self._config = config
        self._tracker = tracker
        self.name = config.name
        if not isinstance(supervisor.device, Rotator):
            raise TypeError(f"{config.name}: device is not a rotator")
        self.caps: RotatorCapabilities = supervisor.device.capabilities
        self.commanded: AzEl | None = None
        self.command_count = 0

    def _device_target(self, target: AzEl) -> AzEl:
        """Return ``target`` in the device frame, clamped to the rotator's stops."""
        sent = to_device_frame(target, self._config)
        return AzEl(
            azimuth_deg=_clamp(sent.azimuth_deg, self.caps.az_min_deg, self.caps.az_max_deg),
            elevation_deg=_clamp(sent.elevation_deg, self.caps.el_min_deg, self.caps.el_max_deg),
        )

    def _antenna_frame(self, position: AzEl) -> AzEl:
        return to_antenna_frame(position, self._config)

    def _within_deadband(self, target: AzEl, elevation_deg: float) -> bool:
        if self.commanded is None:
            return False
        reachable = self._antenna_frame(self._device_target(target))
        band = deadband_for(self._tracker, elevation_deg)
        return (
            abs(reachable.azimuth_deg - self.commanded.azimuth_deg) <= band
            and abs(reachable.elevation_deg - self.commanded.elevation_deg) <= band
        )

    async def command(self, target: AzEl, elevation_deg: float) -> bool:
        """Send ``target`` unless, clamped to the stops, both axes are inside the deadband.

        Args:
            target: Desired pointing in the antenna frame.
            elevation_deg: Elevation selecting the deadband band.

        Returns:
            Whether a command was sent.
        """
        if self._within_deadband(target, elevation_deg):
            return False
        await self.force(target)
        return True

    async def force(self, target: AzEl) -> None:
        """Send ``target`` regardless of the deadband.

        ``commanded`` becomes the position actually sent, back in the antenna frame,
        so a target clamped at a limit is the one the rotator can reach.
        """
        sent = self._device_target(target)
        await self._supervisor.call(lambda device: device.set_position(sent))
        self.command_count += 1
        self.commanded = self._antenna_frame(sent)

    async def readback(self) -> AzEl:
        """Return the current pointing in the antenna frame."""
        position: AzEl = await self._supervisor.call(lambda device: device.get_position())
        return self._antenna_frame(position)

    async def stop(self) -> None:
        """Halt the rotator where it points and forget the last command."""
        self.commanded = None
        await self._supervisor.call(lambda device: device.stop())

    async def park(self) -> None:
        """Drive the rotator to its home position.

        ``commanded`` becomes the home in the antenna frame, or None when the driver
        parks natively without reporting where its home is.
        """
        home: AzEl | None = await self._supervisor.call(lambda device: device.park())
        self.commanded = None if home is None else self._antenna_frame(home)

    def settled(self, previous: AzEl, current: AzEl) -> bool:
        """Report whether two consecutive readbacks differ by less than the deadband.

        Args:
            previous: The earlier readback.
            current: The later readback, whose elevation selects the deadband band.
        """
        band = deadband_for(self._tracker, current.elevation_deg)
        return (
            abs(current.azimuth_deg - previous.azimuth_deg) < band
            and abs(current.elevation_deg - previous.elevation_deg) < band
        )

    async def fault(self, reason: str) -> None:
        """Halt the rotator, then fault the device so the supervisor reconnects it.

        Args:
            reason: Message recorded in the device health.
        """
        try:
            await self.stop()
        except Exception as err:
            _log.warning("%s: stop before fault failed: %r", self.name, err)
        await self._supervisor.fault(reason)


def _clamp(value: float, low: float, high: float) -> float:
    return min(max(value, low), high)
