"""Band-aware choice of which device performs each role for a transponder."""

from typing import Self

from pydantic import BaseModel, ConfigDict, model_validator

from stams.catalog.models import Transponder
from stams.drivers.radio import FrequencyRange, Role


class DeviceSummary(BaseModel):
    """What role selection needs to know about one configured device.

    Attributes:
        name: Configured device name.
        roles: Roles the device may hold.
        coverage: Tunable ranges per role; a role with no entry covers nothing.
        full_duplex: Whether the device can transmit and receive at once.
    """

    name: str
    roles: list[Role]
    coverage: dict[Role, list[FrequencyRange]]
    full_duplex: bool


class Reason(BaseModel):
    """One line explaining a choice.

    Exactly one of ``device`` and ``role`` is set: a reason about a device names it, and a
    reason about a role nobody was chosen for names the role.

    Attributes:
        device: Configured device name the reason is about.
        role: Role left unfilled that the reason is about.
        text: The explanation.
    """

    model_config = ConfigDict(frozen=True)

    device: str | None = None
    role: Role | None = None
    text: str

    @model_validator(mode="after")
    def _exactly_one_subject(self) -> Self:
        if (self.device is None) == (self.role is None):
            msg = "a Reason names exactly one of device and role"
            raise ValueError(msg)
        return self


class Selection(BaseModel):
    """Devices chosen for one transponder.

    Attributes:
        uplink: Device that transmits, if any.
        downlink_primary: Device acting as the operator's receive dial, if any.
        downlink_followers: Other receivers that also cover the downlink.
        rotator: Device that moves the antenna, if any.
        reasons: One explanation per device that took part, then one per role left
            unfilled.
    """

    uplink: str | None
    downlink_primary: str | None
    downlink_followers: list[str]
    rotator: str | None
    reasons: list[Reason]


class _Reasons:
    """Collects explanations while a selection is made."""

    def __init__(self) -> None:
        self._devices: dict[str, str] = {}
        self._roles: dict[Role, str] = {}

    def note(self, device: str, text: str) -> None:
        """Add ``text`` to what is already said about ``device``."""
        known = self._devices.get(device)
        self._devices[device] = f"{known}; {text}" if known else text

    def replace(self, device: str, text: str) -> None:
        """Say ``text`` about ``device``, discarding earlier notes."""
        self._devices[device] = text

    def unfilled(self, role: Role, text: str) -> None:
        """Explain why no device was chosen for ``role``."""
        self._roles[role] = text

    def to_list(self) -> list[Reason]:
        """Return device reasons followed by role reasons."""
        return [Reason(device=d, text=t) for d, t in self._devices.items()] + [
            Reason(role=r, text=t) for r, t in self._roles.items()
        ]


def _mhz(hz: int) -> str:
    return f"{hz / 1_000_000:.3f} MHz"


def _covers(device: DeviceSummary, role: Role, hz: int) -> bool:
    return any(r.low_hz <= hz <= r.high_hz for r in device.coverage.get(role, []))


def _candidates(
    devices: list[DeviceSummary],
    preference: dict[Role, list[str]],
    role: Role,
    reasons: _Reasons,
) -> list[DeviceSummary]:
    by_name = {d.name: d for d in devices}
    preferred: list[DeviceSummary] = []
    for name in preference.get(role, []):
        device = by_name.get(name)
        if device is None or device in preferred:
            continue
        if role in device.roles:
            preferred.append(device)
        else:
            reasons.note(name, f"named in {role.value} preference but does not hold role")
    others = [d for d in devices if role in d.roles and d not in preferred]
    return preferred + others


def _check_overrides(devices: list[DeviceSummary], overrides: dict[Role, str]) -> None:
    by_name = {d.name: d for d in devices}
    for role, name in overrides.items():
        device = by_name.get(name)
        if device is None:
            msg = (
                f"override for {role.value} names unknown device {name!r}; known: {sorted(by_name)}"
            )
            raise ValueError(msg)
        if role not in device.roles:
            msg = f"override for {role.value} names device {name!r}, which does not hold that role"
            raise ValueError(msg)


def _select_uplink(
    candidates: list[DeviceSummary],
    hz: int | None,
    override: str | None,
    reasons: _Reasons,
) -> str | None:
    if hz is None:
        reasons.unfilled(Role.UPLINK, "transponder has no uplink")
        return None
    if override is not None:
        reasons.note(override, "operator override")
        return override
    for device in candidates:
        if _covers(device, Role.UPLINK, hz):
            reasons.note(device.name, f"first device covering {_mhz(hz)} for uplink")
            return device.name
    reasons.unfilled(Role.UPLINK, f"no device covers {_mhz(hz)} for uplink")
    return None


def _explain_primary(primary: str | None, override: str | None, hz: int, reasons: _Reasons) -> None:
    if override is not None:
        reasons.replace(override, "operator override")
    elif primary is None:
        reasons.unfilled(Role.DOWNLINK, f"no available device covers {_mhz(hz)} for downlink")


def _refuse_override(
    override: str | None, blocked: DeviceSummary | None, reasons: _Reasons
) -> bool:
    """Record and report whether a downlink override names the half-duplex uplink holder."""
    if override is None or blocked is None or override != blocked.name:
        return False
    reasons.note(override, "half duplex; holds uplink; override refused")
    return True


def _select_downlink(
    candidates: list[DeviceSummary],
    hz: int | None,
    override: str | None,
    uplink: DeviceSummary | None,
    reasons: _Reasons,
) -> tuple[str | None, list[str]]:
    if hz is None:
        reasons.unfilled(Role.DOWNLINK, "transponder has no downlink")
        return None, []
    blocked = uplink if uplink is not None and not uplink.full_duplex else None
    refused = _refuse_override(override, blocked, reasons)
    if refused:
        override = None
    covering = [d for d in candidates if _covers(d, Role.DOWNLINK, hz)]
    if blocked is not None and not refused and any(d is blocked for d in covering):
        reasons.note(blocked.name, "half duplex; holds uplink")
    primary = override
    followers: list[str] = []
    for device in covering:
        if device is blocked or device.name == primary:
            continue
        if primary is None:
            primary = device.name
            reasons.note(device.name, f"first device covering {_mhz(hz)} for downlink")
        else:
            followers.append(device.name)
            reasons.note(device.name, f"also covers {_mhz(hz)}; follows primary")
    _explain_primary(primary, override, hz, reasons)
    return primary, followers


def _select_rotator(
    candidates: list[DeviceSummary], override: str | None, reasons: _Reasons
) -> str | None:
    if override is not None:
        reasons.note(override, "operator override")
        return override
    if not candidates:
        reasons.unfilled(Role.ROTATOR, "no rotator configured")
        return None
    reasons.note(candidates[0].name, "first rotator in preference order")
    return candidates[0].name


def select_rotator(
    devices: list[DeviceSummary],
    preference: dict[Role, list[str]],
    override: str | None,
) -> str | None:
    """Choose the rotator for a satellite.

    Args:
        devices: Configured devices in configuration order.
        preference: Preferred device names per role, best first.
        override: Operator-chosen rotator, which wins when set.

    Returns:
        The override, else the first rotator in preference order, else None.

    Raises:
        ValueError: The override names an unknown device or one without the rotator role.
    """
    if override is not None:
        _check_overrides(devices, {Role.ROTATOR: override})
    reasons = _Reasons()
    candidates = _candidates(devices, preference, Role.ROTATOR, reasons)
    return _select_rotator(candidates, override, reasons)


def select_devices(
    devices: list[DeviceSummary],
    preference: dict[Role, list[str]],
    transponder: Transponder,
    overrides: dict[Role, str],
) -> Selection:
    """Choose uplink, downlink, followers, and rotator for one transponder.

    Candidates for a role are the devices named in its preference list, then every
    other device holding the role in configuration order. The uplink is decided
    first. A half-duplex device never takes the downlink once it holds the uplink,
    even when a downlink override names it: that override is refused, the downlink
    falls to the next covering candidate, and the device's reason ends with
    ``half duplex; holds uplink; override refused``.

    Args:
        devices: Configured devices in configuration order.
        preference: Preferred device names per role, best first.
        transponder: Transponder whose uplink and downlink centers drive coverage.
        overrides: Operator-chosen device per role; wins regardless of coverage,
            except a downlink override on the half-duplex uplink device.

    Returns:
        The chosen devices and a short reason for each.

    Raises:
        ValueError: If an override names a device that is not configured.
    """
    _check_overrides(devices, overrides)

    reasons = _Reasons()
    by_name = {d.name: d for d in devices}
    pools = {role: _candidates(devices, preference, role, reasons) for role in Role}

    uplink = _select_uplink(
        pools[Role.UPLINK], transponder.uplink_center_hz, overrides.get(Role.UPLINK), reasons
    )
    primary, followers = _select_downlink(
        pools[Role.DOWNLINK],
        transponder.downlink_center_hz,
        overrides.get(Role.DOWNLINK),
        by_name.get(uplink) if uplink is not None else None,
        reasons,
    )
    rotator = _select_rotator(pools[Role.ROTATOR], overrides.get(Role.ROTATOR), reasons)
    return Selection(
        uplink=uplink,
        downlink_primary=primary,
        downlink_followers=followers,
        rotator=rotator,
        reasons=reasons.to_list(),
    )
