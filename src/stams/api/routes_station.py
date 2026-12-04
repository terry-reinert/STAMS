"""Device, manual control, and role routes."""

from collections.abc import Generator
from contextlib import contextmanager
from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Response
from pydantic import BaseModel

from stams.api.deps import ServiceDep, supervisor_or_404
from stams.api.schemas import DeviceOut, error_responses
from stams.config import DeviceConfig, RolesConfig, Settings
from stams.drivers.errors import CommandRejected
from stams.drivers.health import DeviceHealth
from stams.drivers.radio import Mode, RadioCapabilities, Role, Vfo
from stams.drivers.rotator import AzEl, RotatorCapabilities
from stams.service import deep_merge
from stams.station.roles import Selection
from stams.station.supervisor import DeviceSupervisor

router = APIRouter(tags=["station"])


class FrequencyBody(BaseModel):
    """Tune a VFO to ``hz`` hertz."""

    vfo: Vfo
    hz: int


class ModeBody(BaseModel):
    """Set a VFO's operating mode."""

    vfo: Vfo
    mode: Mode


class PttBody(BaseModel):
    """Key (``on``) or unkey a transmitter."""

    on: bool


def _device_out(supervisor: DeviceSupervisor) -> DeviceOut:
    return DeviceOut(
        config=supervisor.config,
        health=supervisor.health,
        capabilities=supervisor.device.capabilities,
    )


def _device_dicts(settings: Settings) -> list[dict[str, Any]]:
    return [d.model_dump(mode="json") for d in settings.devices]


def _device_index(devices: list[dict[str, Any]], name: str) -> int:
    for index, device in enumerate(devices):
        if device["name"] == name:
            return index
    raise HTTPException(status_code=404, detail=f"unknown device {name!r}")


def _renamed_references(settings: Settings, old: str, new: str) -> dict[str, Any]:
    """Return a settings patch pointing every preference and override at ``new``."""

    def swap(name: str) -> str:
        return new if name == old else name

    preference = {
        role.value: [swap(n) for n in names] for role, names in settings.roles.preference.items()
    }
    satellites = []
    for satellite in settings.satellites:
        config = satellite.model_dump(mode="json")
        config["device_overrides"] = {
            role.value: swap(n) for role, n in satellite.device_overrides.items()
        }
        satellites.append(config)
    return {"roles": {"preference": preference}, "satellites": satellites}


@contextmanager
def _rejecting(field: str) -> Generator[None]:
    """Attribute a refusal that names no request field to ``field``."""
    try:
        yield
    except CommandRejected as err:
        if err.field is None:
            err.field = field
        raise


def _require_rotator(supervisor: DeviceSupervisor) -> None:
    if not isinstance(supervisor.device.capabilities, RotatorCapabilities):
        raise CommandRejected(f"device {supervisor.name!r} is not a rotator", field="path.name")


def _require_radio(supervisor: DeviceSupervisor) -> None:
    if not isinstance(supervisor.device.capabilities, RadioCapabilities):
        raise CommandRejected(f"device {supervisor.name!r} is not a radio", field="path.name")


@router.get("/devices")
async def list_devices(service: ServiceDep) -> list[DeviceOut]:
    """List every device with its configuration, health, and capabilities."""
    return [_device_out(s) for s in service.station.devices]


@router.post("/devices", status_code=201, responses=error_responses(409, 422))
async def add_device(service: ServiceDep, device: DeviceConfig) -> DeviceOut:
    """Add a device and connect it."""

    def build(current: Settings) -> dict[str, Any]:
        devices = _device_dicts(current)
        if any(d["name"] == device.name for d in devices):
            raise HTTPException(status_code=409, detail=f"device {device.name!r} already exists")
        return {"devices": [*devices, device.model_dump(mode="json")]}

    await service.modify_settings(build)
    return _device_out(service.station.supervisor(device.name))


@router.patch("/devices/{name}", responses=error_responses(404, 422))
async def patch_device(
    service: ServiceDep,
    name: str,
    patch: Annotated[dict[str, Any], Body(description="Partial DeviceConfig")],
) -> DeviceOut:
    """Patch the device with a partial ``DeviceConfig`` and reconnect it.

    Top-level fields patch individually. A ``settings`` object replaces the stored
    one, so settings of a previous driver do not carry over.

    A new ``name`` also renames the device in ``roles.preference`` and in every
    satellite's ``device_overrides``, in the same settings write.

    The name is looked up in the settings file as it stands, so a device added by
    hand and not yet applied to the station can be patched.
    """
    new_name = patch.get("name", name)

    def build(current: Settings) -> dict[str, Any]:
        devices = _device_dicts(current)
        index = _device_index(devices, name)
        merged = deep_merge(devices[index], patch)
        if "settings" in patch:
            merged["settings"] = patch["settings"]
        devices[index] = merged
        update: dict[str, Any] = {"devices": devices}
        if isinstance(new_name, str) and new_name != name:
            update |= _renamed_references(current, name, new_name)
        return update

    await service.modify_settings(build)
    return _device_out(service.station.supervisor(new_name))


@router.delete("/devices/{name}", status_code=204, responses=error_responses(404))
async def delete_device(service: ServiceDep, name: str) -> Response:
    """Remove a device, including one added by hand that is not yet applied."""

    def build(current: Settings) -> dict[str, Any]:
        devices = _device_dicts(current)
        del devices[_device_index(devices, name)]
        return {"devices": devices}

    await service.modify_settings(build)
    return Response(status_code=204)


@router.post("/devices/{name}/test", responses=error_responses(404))
async def test_device(service: ServiceDep, name: str) -> DeviceHealth:
    """Disconnect and reconnect the device, returning its health afterwards."""
    supervisor_or_404(service, name)
    return await service.retest_device(name)


@router.post(
    "/devices/{name}/rotor",
    status_code=204,
    responses=error_responses(404, 409, 422),
)
async def point_rotor(service: ServiceDep, name: str, target: AzEl) -> Response:
    """Point a rotator at an antenna-frame azimuth and elevation; offsets are added."""
    _require_rotator(supervisor_or_404(service, name))
    await service.station.manual_rotor(name, target)
    return Response(status_code=204)


@router.get("/devices/{name}/position", responses=error_responses(404, 409, 422))
async def rotor_position(service: ServiceDep, name: str) -> AzEl:
    """Read a rotator's azimuth and elevation in the antenna frame; offsets are removed."""
    _require_rotator(supervisor_or_404(service, name))
    return await service.station.rotor_position(name)


@router.post(
    "/devices/{name}/park",
    status_code=204,
    responses=error_responses(404, 409, 422),
)
async def park_rotor(service: ServiceDep, name: str) -> Response:
    """Send a rotator to its home position."""
    _require_rotator(supervisor_or_404(service, name))
    await service.station.manual_park(name)
    return Response(status_code=204)


@router.post(
    "/devices/{name}/frequency",
    status_code=204,
    responses=error_responses(404, 409, 422),
)
async def tune_radio(service: ServiceDep, name: str, body: FrequencyBody) -> Response:
    """Tune a radio VFO."""
    _require_radio(supervisor_or_404(service, name))
    with _rejecting("body.hz"):
        await service.station.manual_frequency(name, body.vfo, body.hz)
    return Response(status_code=204)


@router.post(
    "/devices/{name}/mode",
    status_code=204,
    responses=error_responses(404, 409, 422),
)
async def set_radio_mode(service: ServiceDep, name: str, body: ModeBody) -> Response:
    """Set a radio VFO's operating mode."""
    _require_radio(supervisor_or_404(service, name))
    with _rejecting("body.mode"):
        await service.station.manual_mode(name, body.vfo, body.mode)
    return Response(status_code=204)


@router.post(
    "/devices/{name}/ptt",
    status_code=204,
    responses=error_responses(403, 404, 409, 422),
)
async def set_ptt(service: ServiceDep, name: str, body: PttBody) -> Response:
    """Key or unkey a transmitter; keying is refused with 403 while ``ptt_policy`` is never."""
    _require_radio(supervisor_or_404(service, name))
    await service.station.set_ptt(name, body.on)
    return Response(status_code=204)


@router.get("/roles")
async def get_roles(service: ServiceDep) -> RolesConfig:
    """Return the device preference order for each role."""
    return service.settings.roles


@router.put("/roles", responses=error_responses(422))
async def put_roles(service: ServiceDep, roles: RolesConfig) -> RolesConfig:
    """Replace the device preference order for each role."""

    def build(current: Settings) -> dict[str, Any]:
        cleared: dict[Role, list[str]] = {role: [] for role in current.roles.preference}
        return {"roles": {"preference": {**cleared, **roles.preference}}}

    await service.modify_settings(build)
    return service.settings.roles


@router.get("/roles/selection/{norad_id}", responses=error_responses(404, 409))
async def role_selection(
    service: ServiceDep, norad_id: int, transponder: str | None = None
) -> Selection:
    """Choose devices for one of the satellite's transponders.

    Args:
        service: The running service.
        norad_id: Satellite catalog number.
        transponder: Uuid of the transponder; omitted for the default transponder.
    """
    satellite = await service.catalog.satellite(norad_id)
    if satellite is None:
        raise HTTPException(status_code=404, detail=f"unknown satellite {norad_id}")
    if transponder is not None:
        chosen = next((t for t in satellite.transponders if t.uuid == transponder), None)
        if chosen is None:
            raise HTTPException(
                status_code=404, detail=f"satellite {norad_id} has no transponder {transponder!r}"
            )
    else:
        chosen = satellite.default_transponder
        if chosen is None:
            raise HTTPException(
                status_code=409, detail=f"satellite {norad_id} has no default transponder"
            )
    return service.station.selection_for(satellite, chosen)
