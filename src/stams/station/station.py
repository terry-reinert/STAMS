"""All configured devices, role selection for a pass, and the PTT policy."""

import asyncio
import logging
from collections.abc import Callable, Mapping

from stams.catalog.models import Satellite, Transponder
from stams.config import PttPolicy, Settings, driver_registry_for, validate_drivers
from stams.drivers.errors import CommandRejected
from stams.drivers.radio import Mode, RadioCapabilities, Role, RoleAssignment, Vfo
from stams.drivers.rotator import AzEl, RotatorCapabilities
from stams.station.frame import to_antenna_frame, to_device_frame
from stams.station.roles import DeviceSummary, Selection, select_devices, select_rotator
from stams.station.supervisor import DeviceSupervisor, HealthCallback

_log = logging.getLogger("stams.station")


class PttForbidden(PermissionError):  # noqa: N818 - name fixed by the station interface
    """The PTT policy does not allow keying a transmitter."""

    def __init__(self, device: str, policy: PttPolicy) -> None:
        """Create the error.

        Args:
            device: Device that was asked to key.
            policy: Policy in force.
        """
        super().__init__(f"ptt on {device} forbidden by policy {policy.value}")
        self.device = device
        self.policy = policy


def _vfos(held: list[Role]) -> dict[Role, Vfo]:
    """Receive on MAIN and transmit on SUB when holding both roles, else use CURRENT."""
    if Role.UPLINK in held and Role.DOWNLINK in held:
        return {Role.DOWNLINK: Vfo.MAIN, Role.UPLINK: Vfo.SUB}
    return {held[0]: Vfo.CURRENT}


def _rotator_capabilities(name: str, caps: object) -> RotatorCapabilities:
    if not isinstance(caps, RotatorCapabilities):
        raise CommandRejected(f"{name}: not a rotator")
    return caps


def _check_rotor_target(supervisor: DeviceSupervisor, target: AzEl) -> AzEl:
    """Return ``target`` in the device frame, refusing it outside the rotator's limits.

    The refusal names the target and the limits in the antenna frame the operator uses.
    """
    name, config = supervisor.name, supervisor.config
    caps = _rotator_capabilities(name, supervisor.device.capabilities)
    sent = to_device_frame(target, config)
    axes = (
        ("azimuth", target.azimuth_deg, sent.azimuth_deg, caps.az_min_deg, caps.az_max_deg),
        ("elevation", target.elevation_deg, sent.elevation_deg, caps.el_min_deg, caps.el_max_deg),
    )
    offsets = {"azimuth": config.az_offset_deg, "elevation": config.el_offset_deg}
    for axis, value, device_value, low, high in axes:
        if not low <= device_value <= high:
            shift = offsets[axis]
            msg = (
                f"{name}: {axis} {float(value)} is outside "
                f"{float(low - shift)} to {float(high - shift)}"
            )
            raise CommandRejected(msg, field=f"body.{axis}_deg")
    return sent


class Station:
    """Holds every device supervisor and answers which device does what."""

    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        radios: Mapping[str, type],
        rotators: Mapping[str, type],
    ) -> None:
        """Build a supervisor for each configured device.

        Args:
            settings_provider: Returns the current settings on every call.
            radios: Radio driver classes by name.
            rotators: Rotator driver classes by name.

        Raises:
            ConfigError: A device names an unknown driver or has invalid settings.
        """
        self._settings = settings_provider
        settings = settings_provider()
        validate_drivers(settings, radios, rotators)
        self.devices = [
            DeviceSupervisor(
                cfg, driver_registry_for(cfg, radios, rotators)[cfg.driver], index=index
            )
            for index, cfg in enumerate(settings.devices)
        ]
        self._health_callbacks: list[HealthCallback] = []

    def on_health(self, callback: HealthCallback) -> None:
        """Register ``callback`` on every device, including devices added later."""
        self._health_callbacks.append(callback)
        for supervisor in self.devices:
            supervisor.on_health(callback)

    async def start(self) -> None:
        """Connect every device concurrently."""
        await asyncio.gather(*(d.start() for d in self.devices))

    async def stop(self) -> None:
        """Disconnect every device concurrently."""
        await asyncio.gather(*(d.stop() for d in self.devices))

    async def replace_devices(self, candidate: Station) -> None:
        """Switch to ``candidate``'s devices, restarting only those whose config changed.

        A running supervisor whose ``DeviceConfig`` equals the candidate's by value is
        kept connected. Every other running supervisor is stopped before the candidate's
        new supervisors are started, so a changed device releases its port first. New
        supervisors get every callback registered with ``on_health``.

        Args:
            candidate: A station built from the new settings and not started.
        """
        running = {s.name: s for s in self.devices}
        devices: list[DeviceSupervisor] = []
        fresh: list[DeviceSupervisor] = []
        for supervisor in candidate.devices:
            prior = running.get(supervisor.name)
            if prior is not None and prior.config == supervisor.config:
                devices.append(running.pop(supervisor.name))
            else:
                devices.append(supervisor)
                fresh.append(supervisor)
        for supervisor in fresh:
            for callback in self._health_callbacks:
                supervisor.on_health(callback)
        await asyncio.gather(*(s.stop() for s in running.values()))
        self.devices = devices
        await asyncio.gather(*(s.start() for s in fresh))

    def supervisor(self, name: str) -> DeviceSupervisor:
        """Return the supervisor for a configured device.

        Raises:
            KeyError: No device has that name.
        """
        for candidate in self.devices:
            if candidate.name == name:
                return candidate
        known = [d.name for d in self.devices]
        raise KeyError(f"unknown device {name!r}; configured: {known}")

    def summaries(self) -> list[DeviceSummary]:
        """Describe each device for role selection.

        Coverage comes from the configuration when set, else from the driver.
        """
        result = []
        for sup in self.devices:
            caps = sup.device.capabilities
            is_radio = isinstance(caps, RadioCapabilities)
            coverage = sup.config.coverage or (caps.coverage if is_radio else {})
            result.append(
                DeviceSummary(
                    name=sup.name,
                    roles=sup.config.roles,
                    coverage=coverage,
                    full_duplex=caps.full_duplex if is_radio else False,
                )
            )
        return result

    def selection_for(self, satellite: Satellite, transponder: Transponder) -> Selection:
        """Choose devices for a transponder, honoring the satellite's overrides."""
        return select_devices(
            self.summaries(),
            self._settings().roles.preference,
            transponder,
            satellite.config.device_overrides,
        )

    def assignment_for(self, selection: Selection) -> dict[str, RoleAssignment]:
        """Give each selected radio its roles for the pass and the VFO for each role.

        A radio holding both roles receives on ``Vfo.MAIN`` and transmits on
        ``Vfo.SUB``. A radio holding one role, followers included, uses
        ``Vfo.CURRENT``.

        Args:
            selection: Devices chosen for the transponder.

        Returns:
            One assignment per selected radio: primary downlink, followers, then uplink.
        """
        roles: dict[str, list[Role]] = {}
        for name in (selection.downlink_primary, *selection.downlink_followers):
            if name is not None:
                roles.setdefault(name, []).append(Role.DOWNLINK)
        if selection.uplink is not None:
            roles.setdefault(selection.uplink, []).append(Role.UPLINK)
        return {name: RoleAssignment(roles=held, vfos=_vfos(held)) for name, held in roles.items()}

    def rotator_for(self, satellite: Satellite) -> str | None:
        """Name the rotator for a satellite: its override, else the preference order."""
        return select_rotator(
            self.summaries(),
            self._settings().roles.preference,
            satellite.config.device_overrides.get(Role.ROTATOR),
        )

    async def set_ptt(self, device: str, on: bool) -> None:
        """Key or unkey a transmitter; unkeying is always allowed.

        Raises:
            PttForbidden: Keying while the policy is ``never``; the driver is not called.
        """
        policy = self._settings().ptt_policy
        _log.info("ptt %s requested on %s (policy %s)", on, device, policy.value)
        if on and policy is PttPolicy.NEVER:
            raise PttForbidden(device, policy)
        await self.supervisor(device).call(lambda d: d.set_ptt(on))

    async def manual_rotor(self, name: str, target: AzEl) -> None:
        """Point a rotator at an antenna-frame ``target`` within its limits.

        The device's calibration offsets are added before the limit check and the
        driver call.

        Raises:
            CommandRejected: The target with the offsets is outside the rotator's
                capabilities, or the device is not a rotator; the driver is not called.
        """
        supervisor = self.supervisor(name)
        sent = _check_rotor_target(supervisor, target)
        await supervisor.call(lambda d: d.set_position(sent))

    async def rotor_position(self, name: str) -> AzEl:
        """Read a rotator's pointing direction in the antenna frame.

        Raises:
            CommandRejected: The device is not a rotator; the driver is not called.
        """
        supervisor = self.supervisor(name)
        _rotator_capabilities(name, supervisor.device.capabilities)
        position: AzEl = await supervisor.call(lambda d: d.get_position())
        return to_antenna_frame(position, supervisor.config)

    async def manual_park(self, name: str) -> None:
        """Send a rotator to its home position."""
        await self.supervisor(name).call(lambda d: d.park())

    async def manual_frequency(self, name: str, vfo: Vfo, hz: int) -> None:
        """Tune a radio VFO."""
        await self.supervisor(name).call(lambda d: d.set_frequency(vfo, hz))

    async def manual_mode(self, name: str, vfo: Vfo, mode: Mode) -> None:
        """Set a radio VFO mode."""
        await self.supervisor(name).call(lambda d: d.set_mode(vfo, mode))
