"""Radio control for a pass: modes, subtone, and Doppler retunes on the selected radios."""

import logging
from collections.abc import Awaitable, Callable, Collection, Mapping
from typing import Any, NamedTuple

from stams.catalog.models import Transponder
from stams.doppler.engine import TuneDecision
from stams.doppler.frames import Side, mode_for
from stams.drivers.errors import CommandRejected
from stams.drivers.radio import Mode, Radio, RadioCapabilities, Role, Vfo
from stams.station.roles import Selection
from stams.station.station import Station

_log = logging.getLogger("stams.doppler")

_ROLE = {Side.DOWNLINK: Role.DOWNLINK, Side.UPLINK: Role.UPLINK}


def failure_text(device: str, cause: BaseException) -> str:
    """Describe a radio failure, naming the radio once even when the cause already does.

    Args:
        device: Configured name of the radio.
        cause: The exception it raised.

    Returns:
        ``"<device>: <cause>"``, or the cause text alone when it starts with the name.
        A ``KeyError`` contributes its message unquoted.
    """
    text = str(cause.args[0]) if isinstance(cause, KeyError) and cause.args else str(cause)
    return text if text.startswith(f"{device}:") else f"{device}: {text}"


class RadioError(RuntimeError):
    """A radio failed a command during Doppler control.

    Attributes:
        device: Configured name of the first radio that failed.
        cause: The exception that radio raised.
        failed_sides: Sides whose primary radio failed: DOWNLINK for the primary
            receiver, UPLINK for the transmitter. A failing follower adds neither.
        errors: Every radio that failed and the exception it raised, in the order
            tried, starting with ``device``.
    """

    def __init__(
        self,
        device: str,
        cause: BaseException,
        *,
        failed_sides: frozenset[Side] = frozenset(),
        errors: Mapping[str, BaseException] | None = None,
    ) -> None:
        """Create the error.

        Args:
            device: Configured name of the first radio that failed.
            cause: The exception that radio raised.
            failed_sides: Sides whose primary radio failed.
            errors: Every failed radio and its exception; just ``device`` when omitted.
        """
        super().__init__(failure_text(device, cause))
        self.device = device
        self.cause = cause
        self.failed_sides = failed_sides
        self.errors: dict[str, BaseException] = dict(errors or {device: cause})


def _is_unsupported(err: Exception) -> bool:
    """Whether a command failed only because the radio lacks it."""
    if isinstance(err, NotImplementedError):
        return True
    return isinstance(err, CommandRejected) and "not supported" in str(err)


class _Target(NamedTuple):
    """One ``set_frequency`` call; ``side`` is set only for a side's primary radio."""

    device: str
    vfo: Vfo
    hz: int
    side: Side | None = None


async def _set_subtone(radio: Radio, device: str, hz: float | None) -> None:
    """Set or clear the tone on a tone-capable radio, ignoring a driver that lacks the command."""
    try:
        await radio.set_subtone(hz)
    except NotImplementedError as err:
        _log.debug("%s: subtone %s not applied: %s", device, hz, err)


class RadioControl:
    """Drives the radios selected for one transponder through the station supervisors.

    Attributes:
        uplink: Radio that transmits, if any.
        downlink: Primary receiver whose dial the operator turns, if any.
        followers: Other receivers tuned to the same downlink.
        down_mode: Downlink mode from the catalog, None when it names none.
        up_mode: Uplink mode from the catalog, None when it names none.
        retune_count: Successful ``set_frequency`` calls made by ``tune``.
    """

    def __init__(self, station: Station, selection: Selection, transponder: Transponder) -> None:
        """Prepare control of the selected radios; nothing is sent yet.

        Args:
            station: Station whose supervisors carry every radio command.
            selection: Devices chosen for the transponder.
            transponder: Transponder the pass works.
        """
        self._station = station
        self._transponder = transponder
        self._assignment = station.assignment_for(selection)
        self.uplink = selection.uplink
        self.downlink = selection.downlink_primary
        self.followers = list(selection.downlink_followers)
        inverting = transponder.inverting
        self.down_mode = mode_for(transponder.downlink_mode, Side.DOWNLINK, inverting)
        self.up_mode = mode_for(transponder.uplink_mode, Side.UPLINK, inverting)
        self.retune_count = 0

    def _device(self, side: Side) -> str | None:
        return self.downlink if side is Side.DOWNLINK else self.uplink

    def _vfo(self, device: str, side: Side) -> Vfo:
        return self._assignment[device].vfos[_ROLE[side]]

    async def _call(
        self, device: str, fn: Callable[[Any], Awaitable[Any]], *, side: Side | None = None
    ) -> Any:
        """Run one command on a radio, naming the radio in any error.

        Raises:
            RadioError: The command failed; ``failed_sides`` holds ``side`` when given.
        """
        try:
            return await self._station.supervisor(device).call(fn)
        except Exception as err:
            sides = frozenset({side}) if side is not None else frozenset()
            raise RadioError(device, err, failed_sides=sides) from err

    @property
    def devices(self) -> list[str]:
        """Every selected radio: primary downlink, followers, then uplink."""
        return list(self._assignment)

    def connection(self, device: str) -> int | None:
        """Return the number of a radio's current connection.

        Args:
            device: Configured name of the radio.

        Returns:
            The supervisor's connection number, which changes on every reconnect, or
            None when the station no longer has the radio.
        """
        try:
            return self._station.supervisor(device).connection
        except KeyError:
            return None

    def _capabilities(self, device: str) -> RadioCapabilities:
        """Return a radio's capabilities.

        Raises:
            RadioError: The station no longer has the device, or it is not a radio.
        """
        try:
            caps = self._station.supervisor(device).device.capabilities
        except KeyError as err:
            raise RadioError(device, err) from err
        if not isinstance(caps, RadioCapabilities):
            raise RadioError(device, TypeError(f"{device}: not a radio"))
        return caps

    @property
    def recording_devices(self) -> list[str]:
        """Selected radios whose application can record, in ``devices`` order.

        A radio the station no longer has is left out.
        """
        names: list[str] = []
        for device in self._assignment:
            try:
                if self._capabilities(device).recording:
                    names.append(device)
            except RadioError:
                continue
        return names

    def can_read(self, side: Side) -> bool:
        """Return whether the radio for ``side`` reports its dial frequency.

        Args:
            side: Primary downlink or uplink.

        Returns:
            The radio's ``vfo_readback`` capability, False when the side has no radio.

        Raises:
            RadioError: The station no longer has the radio, or it is not a radio.
        """
        device = self._device(side)
        return device is not None and self._capabilities(device).vfo_readback

    async def read(self, side: Side) -> int | None:
        """Read the dial of the primary downlink or uplink radio on its assigned VFO.

        Args:
            side: Primary downlink or uplink.

        Returns:
            The frequency in hertz, or None when the side has no radio.

        Raises:
            RadioError: The radio failed the read; ``failed_sides`` holds ``side``.
        """
        device = self._device(side)
        if device is None:
            return None
        vfo = self._vfo(device, side)
        hz: int = await self._call(device, lambda d: d.get_frequency(vfo), side=side)
        return hz

    async def configure(self, devices: Collection[str] | None = None) -> None:
        """Assign roles to the selected radios, then set their modes and the uplink tone.

        Each radio gets ``configure`` with its assignment. Each side's VFO gets its
        catalog mode when one is recognised and the radio offers it; a mode the radio
        does not offer is skipped with a warning, and the radio is still tuned. An
        uplink radio that supports tones gets the transponder's tone, or a clear when
        the transponder has none; a radio without tone support gets no tone command.
        Every radio is tried even after one fails; a radio stops at its own first
        failed command.

        Args:
            devices: Radios to configure; every selected radio when None.

        Raises:
            RadioError: For the first radio that failed, after every radio was tried,
                with ``errors`` holding every failed radio.
        """
        errors: dict[str, BaseException] = {}
        for device in self._assignment:
            if devices is not None and device not in devices:
                continue
            try:
                await self._configure_device(device)
            except RadioError as err:
                _log.debug("%s: configure failed: %s", device, err.cause)
                errors[device] = err.cause
        if errors:
            device, cause = next(iter(errors.items()))
            raise RadioError(device, cause, errors=errors) from cause

    async def _configure_device(self, device: str) -> None:
        assignment = self._assignment[device]
        await self._call(device, lambda d: d.configure(assignment))
        if device == self.downlink or device in self.followers:
            await self._set_mode(device, Side.DOWNLINK, self.down_mode)
        if device == self.uplink:
            await self._set_mode(device, Side.UPLINK, self.up_mode)
            await self._configure_subtone(device)

    async def _set_mode(self, device: str, side: Side, mode: Mode | None) -> None:
        if mode is None:
            return
        vfo = self._vfo(device, side)
        if mode not in self._capabilities(device).modes:
            _log.warning(
                "%s: does not offer %s; leaving %s in its current mode", device, mode.name, vfo.name
            )
            return
        await self._call(device, lambda d: d.set_mode(vfo, mode))

    async def _configure_subtone(self, device: str) -> None:
        hz = self._transponder.subtone_hz
        if not self._capabilities(device).subtone:
            if hz is not None:
                _log.warning("%s: cannot set the transponder's %s Hz tone", device, hz)
            return
        await self._call(device, lambda d: _set_subtone(d, device, hz))

    async def set_recording(self, on: bool, devices: Collection[str] | None = None) -> None:
        """Start or stop the recorder of every selected radio that has one.

        A radio that does not support the command is logged at debug and not counted
        as a failure. Every radio is tried even after one fails.

        Args:
            on: True at AOS, False at LOS.
            devices: Radios to command; every recording-capable radio when None.

        Raises:
            RadioError: For the first radio that failed, after every radio was tried,
                with ``errors`` holding every failed radio.
        """
        errors: dict[str, BaseException] = {}
        for device in self.recording_devices:
            if devices is not None and device not in devices:
                continue
            try:
                await self._station.supervisor(device).call(lambda d: d.set_recording(on))
            except Exception as err:
                if _is_unsupported(err):
                    _log.debug("%s: recording %s not applied: %s", device, on, err)
                    continue
                _log.debug("%s: recording %s failed: %s", device, on, err)
                errors[device] = err
        if errors:
            device, cause = next(iter(errors.items()))
            raise RadioError(device, cause, errors=errors) from cause

    def _targets(self, decision: TuneDecision) -> list[_Target]:
        targets: list[_Target] = []
        if decision.send_down and self.downlink is not None:
            hz = decision.f_down_radio
            vfo = self._vfo(self.downlink, Side.DOWNLINK)
            targets.append(_Target(self.downlink, vfo, hz, Side.DOWNLINK))
            targets += [_Target(d, self._vfo(d, Side.DOWNLINK), hz) for d in self.followers]
        if decision.send_up and self.uplink is not None and decision.f_up_radio is not None:
            vfo = self._vfo(self.uplink, Side.UPLINK)
            targets.append(_Target(self.uplink, vfo, decision.f_up_radio, Side.UPLINK))
        return targets

    async def tune(self, decision: TuneDecision, *, skip: Collection[str] = ()) -> list[str]:
        """Send a decision's radio frequencies to the radios for each flagged side.

        The downlink goes to the primary and every follower, the uplink to the uplink
        radio. Every radio is tried even after one fails.

        Args:
            decision: Frequencies and which sides to send.
            skip: Radios to leave untouched this time.

        Returns:
            Names of the radios tuned, each once, in the order first tuned.

        Raises:
            RadioError: For the first radio that failed, after every radio was tried,
                with ``failed_sides`` naming each side whose primary radio failed and
                ``errors`` holding every failed radio.
        """
        tuned: list[str] = []
        errors: dict[str, Exception] = {}
        failed_sides: set[Side] = set()
        for device, vfo, hz, side in self._targets(decision):
            if device in skip:
                continue
            try:
                await self._station.supervisor(device).call(
                    lambda d, v=vfo, f=hz: d.set_frequency(v, f)
                )
            except Exception as err:
                _log.debug("%s: tuning %s to %d Hz failed: %s", device, vfo.name, hz, err)
                errors.setdefault(device, err)
                if side is not None:
                    failed_sides.add(side)
                continue
            self.retune_count += 1
            if device not in tuned:
                tuned.append(device)
        if errors:
            device, cause = next(iter(errors.items()))
            sides = frozenset(failed_sides)
            raise RadioError(device, cause, failed_sides=sides, errors=errors) from cause
        return tuned
