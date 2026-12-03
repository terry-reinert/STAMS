"""Band-aware choice of which device performs each role for a transponder."""

from pydantic import BaseModel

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


class Selection(BaseModel):
    """Devices chosen for one transponder.

    Attributes:
        uplink: Device that transmits, if any.
        downlink_primary: Device acting as the operator's receive dial, if any.
        downlink_followers: Other receivers that also cover the downlink.
        rotator: Device that moves the antenna, if any.
        reasons: One-line explanation per device name, or per role name when
            no device was chosen for that role.
    """

    uplink: str | None
    downlink_primary: str | None
    downlink_followers: list[str]
    rotator: str | None
    reasons: dict[str, str]


def _note(reasons: dict[str, str], key: str, text: str) -> None:
    reasons[key] = f"{reasons[key]}; {text}" if key in reasons else text


def _mhz(hz: int) -> str:
    return f"{hz / 1_000_000:.3f} MHz"


def _covers(device: DeviceSummary, role: Role, hz: int) -> bool:
    return any(r.low_hz <= hz <= r.high_hz for r in device.coverage.get(role, []))


def _candidates(
    devices: list[DeviceSummary],
    preference: dict[Role, list[str]],
    role: Role,
    reasons: dict[str, str],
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
            _note(reasons, name, f"named in {role.value} preference but does not hold role")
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
    reasons: dict[str, str],
) -> str | None:
    if hz is None:
        reasons["uplink"] = "transponder has no uplink"
        return None
    if override is not None:
        _note(reasons, override, "operator override")
        return override
    for device in candidates:
        if _covers(device, Role.UPLINK, hz):
            _note(reasons, device.name, f"first device covering {_mhz(hz)} for uplink")
            return device.name
    reasons["uplink"] = f"no device covers {_mhz(hz)} for uplink"
    return None


def _explain_primary(
    primary: str | None, override: str | None, hz: int, reasons: dict[str, str]
) -> None:
    if override is not None:
        reasons[override] = "operator override"
    elif primary is None:
        reasons["downlink"] = f"no available device covers {_mhz(hz)} for downlink"


def _select_downlink(
    candidates: list[DeviceSummary],
    hz: int | None,
    override: str | None,
    uplink: DeviceSummary | None,
    reasons: dict[str, str],
) -> tuple[str | None, list[str]]:
    if hz is None:
        reasons["downlink"] = "transponder has no downlink"
        return None, []
    blocked = uplink if uplink is not None and not uplink.full_duplex else None
    primary = override
    followers: list[str] = []
    for device in candidates:
        if not _covers(device, Role.DOWNLINK, hz):
            continue
        if device is blocked:
            if device.name != override:
                _note(reasons, device.name, "half duplex; holds uplink")
        elif primary is None:
            primary = device.name
            _note(reasons, device.name, f"first device covering {_mhz(hz)} for downlink")
        elif device.name != primary:
            followers.append(device.name)
            _note(reasons, device.name, f"also covers {_mhz(hz)}; follows primary")
    _explain_primary(primary, override, hz, reasons)
    return primary, followers


def _select_rotator(
    candidates: list[DeviceSummary], override: str | None, reasons: dict[str, str]
) -> str | None:
    if override is not None:
        _note(reasons, override, "operator override")
        return override
    if not candidates:
        reasons["rotator"] = "no rotator configured"
        return None
    _note(reasons, candidates[0].name, "first rotator in preference order")
    return candidates[0].name


def select_devices(
    devices: list[DeviceSummary],
    preference: dict[Role, list[str]],
    transponder: Transponder,
    overrides: dict[Role, str],
) -> Selection:
    """Choose uplink, downlink, followers, and rotator for one transponder.

    Candidates for a role are the devices named in its preference list, then every
    other device holding the role in configuration order. The uplink is decided
    first. A half-duplex device never takes the downlink once it holds the uplink.

    Args:
        devices: Configured devices in configuration order.
        preference: Preferred device names per role, best first.
        transponder: Transponder whose uplink and downlink centers drive coverage.
        overrides: Operator-chosen device per role; wins regardless of coverage.

    Returns:
        The chosen devices and a short reason for each.

    Raises:
        ValueError: If an override names a device that is not configured.
    """
    _check_overrides(devices, overrides)
    reasons: dict[str, str] = {}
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
        reasons=reasons,
    )
