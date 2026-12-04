"""Tests for device, manual control, and role routes."""

from typing import Any

import httpx
import pytest

from stams.api.app import create_app
from stams.config import load_settings
from stams.drivers.health import DeviceState
from stams.drivers.radio import Role
from stams.drivers.rotator import AzEl
from stams.service import Service
from tests.api.conftest import SETTINGS


async def test_list_devices_has_config_health_and_capabilities(api: httpx.AsyncClient) -> None:
    devices = {d["config"]["name"]: d for d in (await api.get("/devices")).json()}
    assert set(devices) == {"radio", "rot"}
    assert devices["radio"]["health"]["state"] == "connected"
    assert devices["radio"]["capabilities"]["full_duplex"] is True
    assert "az_max_deg" in devices["rot"]["capabilities"]


async def test_post_device_adds_and_persists(api: httpx.AsyncClient, service: Service) -> None:
    body = {"name": "radio2", "driver": "sim", "roles": ["downlink"]}
    response = await api.post("/devices", json=body)
    assert response.status_code == 201
    assert response.json()["config"]["name"] == "radio2"
    assert response.json()["health"]["state"] == "connected"
    assert [d.name for d in service.settings.devices] == ["radio", "rot", "radio2"]


async def test_post_device_with_unknown_driver_422_names_field(api: httpx.AsyncClient) -> None:
    response = await api.post("/devices", json={"name": "x", "driver": "nope"})
    assert response.status_code == 422
    [error] = response.json()["detail"]
    assert error["field"] == "devices[2].driver"
    assert "nope" in error["message"]


async def test_post_device_with_existing_name_is_409(api: httpx.AsyncClient) -> None:
    response = await api.post("/devices", json={"name": "radio", "driver": "sim"})
    assert response.status_code == 409
    assert "radio" in response.json()["detail"]


async def test_patch_device_merges_settings(api: httpx.AsyncClient, service: Service) -> None:
    response = await api.patch("/devices/radio", json={"settings": {"full_duplex": False}})
    assert response.status_code == 200
    assert response.json()["capabilities"]["full_duplex"] is False
    assert response.json()["config"]["roles"] == ["uplink", "downlink"]
    assert service.settings.devices[0].settings == {"full_duplex": False}


async def test_patch_device_replaces_settings_when_the_driver_changes(
    api: httpx.AsyncClient, service: Service
) -> None:
    await api.patch("/devices/radio", json={"settings": {"full_duplex": False}})
    response = await api.patch(
        "/devices/radio", json={"driver": "sim", "settings": {"coverage_mhz": [[144, 148]]}}
    )
    assert response.status_code == 200
    assert "full_duplex" not in response.json()["config"]["settings"]
    assert service.settings.devices[0].settings == {"coverage_mhz": [[144, 148]]}
    assert service.settings.devices[0].roles == [Role.UPLINK, Role.DOWNLINK]
    assert "full_duplex" not in load_settings(service.settings_path).devices[0].settings


async def test_patch_unknown_device_is_404(api: httpx.AsyncClient) -> None:
    response = await api.patch("/devices/nope", json={"roles": []})
    assert response.status_code == 404
    assert "nope" in response.json()["detail"]


async def test_patch_rotator_home_outside_limits_422_names_field(
    api: httpx.AsyncClient,
) -> None:
    body = {
        "driver": "gs232",
        "settings": {"port": "/dev/null", "az_max_deg": 360, "home_az_deg": 400},
    }
    response = await api.patch("/devices/rot", json=body)
    assert response.status_code == 422
    assert response.json()["detail"][0]["field"] == "devices[1].settings.home_az_deg"


async def test_patch_device_invalid_settings_422(api: httpx.AsyncClient) -> None:
    response = await api.patch("/devices/rot", json={"settings": {"slew_deg_s": -1}})
    assert response.status_code == 422


async def test_delete_device(api: httpx.AsyncClient, service: Service) -> None:
    assert (await api.delete("/devices/rot")).status_code == 204
    assert [d.name for d in service.settings.devices] == ["radio"]
    assert (await api.delete("/devices/rot")).status_code == 404


async def test_delete_device_still_in_preference_is_422(
    api: httpx.AsyncClient, service: Service
) -> None:
    await api.put("/roles", json={"preference": {"rotator": ["rot"]}})
    response = await api.delete("/devices/rot")
    assert response.status_code == 422
    assert response.json()["detail"][0]["field"] == "roles.preference.rotator[0]"
    assert [d.name for d in service.settings.devices] == ["radio", "rot"]


async def test_override_naming_unknown_device_is_422_and_selection_still_works(
    api: httpx.AsyncClient,
) -> None:
    satellites = [{"norad_id": 25544, "device_overrides": {"downlink": "gone"}}]
    response = await api.patch("/settings", json={"satellites": satellites})
    assert response.status_code == 422
    assert response.json()["detail"][0]["field"] == "satellites[0].device_overrides.downlink"
    assert (await api.get("/roles/selection/25544")).status_code == 200


async def test_delete_device_named_by_override_is_422(api: httpx.AsyncClient) -> None:
    satellites = [{"norad_id": 25544, "device_overrides": {"rotator": "rot"}}]
    assert (await api.patch("/settings", json={"satellites": satellites})).status_code == 200
    response = await api.delete("/devices/rot")
    assert response.status_code == 422
    assert (await api.get("/roles/selection/25544")).status_code == 200


async def test_device_test_returns_health(api: httpx.AsyncClient, service: Service) -> None:
    queue = service.events.subscribe()
    response = await api.post("/devices/radio/test")
    assert response.status_code == 200
    assert response.json()["state"] == "connected"
    states = [queue.get_nowait()["data"]["state"] for _ in range(queue.qsize())]
    assert states == ["disconnected", "connecting", "connected"]


async def test_device_test_unknown_device_404(api: httpx.AsyncClient) -> None:
    assert (await api.post("/devices/nope/test")).status_code == 404


async def test_rotor_park_frequency_and_mode_reach_the_drivers(
    api: httpx.AsyncClient, service: Service
) -> None:
    radio: Any = service.station.supervisor("radio").device
    ok = await api.post("/devices/rot/rotor", json={"azimuth_deg": 90, "elevation_deg": 10})
    assert ok.status_code == 204
    assert (await api.post("/devices/rot/park")).status_code == 204
    freq = await api.post("/devices/radio/frequency", json={"vfo": "main", "hz": 145_900_000})
    assert freq.status_code == 204
    mode = await api.post("/devices/radio/mode", json={"vfo": "main", "mode": "usb"})
    assert mode.status_code == 204
    assert any(c.startswith("set_frequency") for c in radio.commands)
    assert any(c.startswith("set_mode") for c in radio.commands)


async def test_rotor_target_outside_limits_is_422(api: httpx.AsyncClient, service: Service) -> None:
    response = await api.post("/devices/rot/rotor", json={"azimuth_deg": 9999, "elevation_deg": 10})
    assert response.status_code == 422
    [error] = response.json()["detail"]
    assert error["field"] == "body.azimuth_deg"
    assert "azimuth 9999.0 is outside" in error["message"]
    assert service.station.supervisor("rot").health.state is DeviceState.CONNECTED


async def test_rotor_position_follows_goto(
    api: httpx.AsyncClient, service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [1000.0]
    rotator: Any = service.station.supervisor("rot").device
    monkeypatch.setattr(rotator, "_clock", lambda: clock[0])
    monkeypatch.setattr(rotator, "_last_time", clock[0])
    start = await api.get("/devices/rot/position")
    assert start.status_code == 200
    assert start.json() == {"azimuth_deg": 0.0, "elevation_deg": 0.0}
    await api.post("/devices/rot/rotor", json={"azimuth_deg": 90, "elevation_deg": 30})
    clock[0] += 5
    moved = await api.get("/devices/rot/position")
    assert moved.json() == {"azimuth_deg": 30.0, "elevation_deg": 30.0}


OFFSET_SETTINGS = SETTINGS.replace(
    'name = "rot"\ndriver = "sim"\nroles = ["rotator"]\n',
    'name = "rot"\ndriver = "sim"\nroles = ["rotator"]\naz_offset_deg = 10.0\n'
    "el_offset_deg = -5.0\n",
)


@pytest.mark.parametrize("settings_toml", [OFFSET_SETTINGS])
async def test_rotor_goto_and_position_use_the_antenna_frame(
    api: httpx.AsyncClient, service: Service
) -> None:
    rotator: Any = service.station.supervisor("rot").device
    assert service.station.supervisor("rot").config.az_offset_deg == 10.0
    start = await api.get("/devices/rot/position")
    assert start.json() == {"azimuth_deg": -10.0, "elevation_deg": 5.0}
    ok = await api.post("/devices/rot/rotor", json={"azimuth_deg": 90, "elevation_deg": 30})
    assert ok.status_code == 204
    assert rotator._target == AzEl(azimuth_deg=100, elevation_deg=25)
    refused = await api.post("/devices/rot/rotor", json={"azimuth_deg": 445, "elevation_deg": 30})
    assert refused.status_code == 422
    assert "azimuth 445.0 is outside -10.0 to 440.0" in refused.json()["detail"][0]["message"]


async def test_rotor_position_errors(api: httpx.AsyncClient, service: Service) -> None:
    assert (await api.get("/devices/nope/position")).status_code == 404
    wrong_kind = await api.get("/devices/radio/position")
    assert wrong_kind.status_code == 422
    assert wrong_kind.json() == {
        "detail": [{"field": "path.name", "message": "device 'radio' is not a rotator"}]
    }
    await service.station.supervisor("rot").stop()
    assert (await api.get("/devices/rot/position")).status_code == 409


async def test_manual_control_on_wrong_device_kind_is_422(api: httpx.AsyncClient) -> None:
    rotor = await api.post("/devices/radio/rotor", json={"azimuth_deg": 1, "elevation_deg": 1})
    assert rotor.status_code == 422
    assert rotor.json()["detail"] == [
        {"field": "path.name", "message": "device 'radio' is not a rotator"}
    ]
    freq = await api.post("/devices/rot/frequency", json={"vfo": "main", "hz": 1})
    assert freq.status_code == 422
    assert freq.json()["detail"][0]["field"] == "path.name"


async def test_out_of_coverage_tuning_is_422_and_device_stays_connected(
    api: httpx.AsyncClient, service: Service
) -> None:
    response = await api.post("/devices/radio/frequency", json={"vfo": "main", "hz": 10})
    assert response.status_code == 422
    [error] = response.json()["detail"]
    assert error["field"] == "body.hz"
    assert "outside coverage" in error["message"]
    assert service.station.supervisor("radio").health.state is DeviceState.CONNECTED


async def test_unsupported_command_is_422_and_device_stays_connected(service: Service) -> None:
    app = create_app(service)

    async def unsupported(device: Any) -> None:
        raise NotImplementedError("subtone")

    @app.post("/probe/subtone")
    async def probe() -> None:
        await service.station.supervisor("radio").call(unsupported)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        response = await client.post("/probe/subtone")
    assert response.status_code == 422
    assert response.json() == {"detail": [{"field": "body", "message": "radio: not supported"}]}
    assert service.station.supervisor("radio").health.state is DeviceState.CONNECTED


async def test_not_implemented_outside_a_device_call_is_a_server_error(service: Service) -> None:
    app = create_app(service)

    @app.post("/probe/unfinished")
    async def probe() -> None:
        raise NotImplementedError("not written yet")

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        response = await client.post("/probe/unfinished")
    assert response.status_code == 500


async def test_manual_control_unknown_device_404(api: httpx.AsyncClient) -> None:
    assert (await api.post("/devices/nope/park")).status_code == 404


async def test_manual_control_on_disconnected_device_is_409(
    api: httpx.AsyncClient, service: Service
) -> None:
    await service.station.supervisor("rot").stop()
    response = await api.post("/devices/rot/park")
    assert response.status_code == 409
    assert service.station.supervisor("rot").health.state is DeviceState.DISCONNECTED
    assert "rot" in response.json()["detail"]


async def test_ptt_forbidden_returns_403(api: httpx.AsyncClient) -> None:
    response = await api.post("/devices/radio/ptt", json={"on": True})
    assert response.status_code == 403
    assert response.json() == {"detail": "ptt_policy is never"}


async def test_ptt_allowed_when_policy_manual_and_unkey_always_allowed(
    api: httpx.AsyncClient,
) -> None:
    assert (await api.post("/devices/radio/ptt", json={"on": False})).status_code == 204
    await api.patch("/settings", json={"ptt_policy": "manual"})
    assert (await api.post("/devices/radio/ptt", json={"on": True})).status_code == 204


async def test_roles_get_and_put_replace(api: httpx.AsyncClient, service: Service) -> None:
    await api.put("/roles", json={"preference": {"uplink": ["radio"], "downlink": ["radio"]}})
    assert (await api.get("/roles")).json() == {
        "preference": {"uplink": ["radio"], "downlink": ["radio"]}
    }
    replaced = await api.put("/roles", json={"preference": {"uplink": ["radio"]}})
    assert replaced.json()["preference"].get("downlink", []) == []
    assert service.settings.roles.preference[Role.UPLINK] == ["radio"]


async def test_roles_put_unknown_role_422(api: httpx.AsyncClient) -> None:
    assert (await api.put("/roles", json={"preference": {"nope": []}})).status_code == 422


async def test_selection_for_default_transponder(api: httpx.AsyncClient) -> None:
    response = await api.get("/roles/selection/25544")
    assert response.status_code == 200
    body = response.json()
    assert body["uplink"] == "radio"
    assert body["downlink_primary"] == "radio"
    assert body["rotator"] == "rot"


async def test_selection_unknown_satellite_404(api: httpx.AsyncClient) -> None:
    assert (await api.get("/roles/selection/99999")).status_code == 404


async def test_selection_without_transponder_409(api: httpx.AsyncClient) -> None:
    response = await api.get("/roles/selection/7530")
    assert response.status_code == 409
    assert "transponder" in response.json()["detail"]


@pytest.mark.parametrize("path", ["/devices/radio/ptt", "/devices/radio/frequency"])
async def test_bad_bodies_are_validation_errors(api: httpx.AsyncClient, path: str) -> None:
    response = await api.post(path, json={"unexpected": 1})
    assert response.status_code == 422


async def test_bad_hz_in_body_is_a_field_list_with_body_prefix(api: httpx.AsyncClient) -> None:
    response = await api.post("/devices/radio/frequency", json={"vfo": "main", "hz": "fast"})
    assert response.status_code == 422
    [error] = response.json()["detail"]
    assert error["field"] == "body.hz"
    assert set(error) == {"field", "message"}


async def test_patch_device_with_bad_settings_names_the_device_position(
    api: httpx.AsyncClient,
) -> None:
    response = await api.patch("/devices/rot", json={"settings": {"slew_deg_s": "fast"}})
    assert response.status_code == 422
    assert response.json()["detail"][0]["field"].startswith("devices[1].settings.")


async def test_selection_reasons_are_a_list_of_device_or_role_reasons(
    api: httpx.AsyncClient,
) -> None:
    response = await api.get("/roles/selection/25544")
    assert response.status_code == 200
    reasons = response.json()["reasons"]
    assert isinstance(reasons, list)
    assert all(set(r) == {"device", "role", "text"} for r in reasons)
    assert all((r["device"] is None) != (r["role"] is None) for r in reasons)


async def test_malformed_json_body_is_field_body(api: httpx.AsyncClient) -> None:
    response = await api.post(
        "/devices/radio/frequency",
        content=b'{"vfo": ',
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 422
    assert [e["field"] for e in response.json()["detail"]] == ["body"]


async def test_rename_device_rewrites_preferences_and_overrides(
    api: httpx.AsyncClient, service: Service
) -> None:
    await api.put("/roles", json={"preference": {"uplink": ["radio"], "rotator": ["rot"]}})
    satellites = [{"norad_id": 25544, "device_overrides": {"downlink": "radio", "rotator": "rot"}}]
    assert (await api.patch("/settings", json={"satellites": satellites})).status_code == 200
    queue = service.events.subscribe()

    response = await api.patch("/devices/radio", json={"name": "vhf"})

    assert response.status_code == 200, response.json()
    assert response.json()["config"]["name"] == "vhf"
    saved = load_settings(service.settings_path)
    assert saved == service.settings
    assert saved.roles.preference == {Role.UPLINK: ["vhf"], Role.ROTATOR: ["rot"]}
    overrides = next(s for s in saved.satellites if s.norad_id == 25544).device_overrides
    assert overrides == {Role.DOWNLINK: "vhf", Role.ROTATOR: "rot"}
    changes = [
        e["data"]
        for e in [queue.get_nowait() for _ in range(queue.qsize())]
        if e["type"] == "settings.changed"
    ]
    assert changes == [{"changed": ["devices", "roles", "satellites"]}]
    assert (await api.get("/roles/selection/25544")).json()["downlink_primary"] == "vhf"


async def test_rename_device_onto_existing_name_is_422(
    api: httpx.AsyncClient, service: Service
) -> None:
    await api.put("/roles", json={"preference": {"uplink": ["radio"]}})
    response = await api.patch("/devices/radio", json={"name": "rot"})
    assert response.status_code == 422
    assert [d.name for d in service.settings.devices] == ["radio", "rot"]
    assert service.settings.roles.preference == {Role.UPLINK: ["radio"]}


async def test_device_route_keeps_a_hand_edit_the_watcher_has_not_seen(
    api: httpx.AsyncClient, service: Service
) -> None:
    text = service.settings_path.read_text()
    service.settings_path.write_text(
        text + '\n[[devices]]\nname = "hand"\ndriver = "sim"\nroles = ["downlink"]\n'
    )
    response = await api.post("/devices", json={"name": "api", "driver": "sim"})
    assert response.status_code == 201, response.json()
    saved = load_settings(service.settings_path)
    assert [d.name for d in saved.devices] == ["radio", "rot", "hand", "api"]
    assert [d.name for d in service.station.devices] == ["radio", "rot", "hand", "api"]


async def test_selection_for_a_named_transponder(api: httpx.AsyncClient) -> None:
    satellite = (await api.get("/satellites/25544")).json()
    uuid = satellite["transponders"][0]["uuid"]
    response = await api.get("/roles/selection/25544", params={"transponder": uuid})
    assert response.status_code == 200
    assert response.json()["downlink_primary"] == "radio"


async def test_selection_for_an_unknown_transponder_is_404(api: httpx.AsyncClient) -> None:
    response = await api.get("/roles/selection/25544", params={"transponder": "nope"})
    assert response.status_code == 404
    assert "nope" in response.json()["detail"]


HAND_ADDED_DEVICE = '\n[[devices]]\nname = "hand"\ndriver = "sim"\nroles = ["downlink"]\n'


async def test_patch_finds_a_hand_added_device_before_the_watcher_applies_it(
    api: httpx.AsyncClient, service: Service
) -> None:
    service.settings_path.write_text(service.settings_path.read_text() + HAND_ADDED_DEVICE)
    response = await api.patch("/devices/hand", json={"roles": ["uplink"]})
    assert response.status_code == 200, response.json()
    assert load_settings(service.settings_path).devices[-1].roles == [Role.UPLINK]
    assert service.station.supervisor("hand").config.roles == [Role.UPLINK]


async def test_delete_finds_a_hand_added_device_before_the_watcher_applies_it(
    api: httpx.AsyncClient, service: Service
) -> None:
    service.settings_path.write_text(service.settings_path.read_text() + HAND_ADDED_DEVICE)
    assert (await api.delete("/devices/hand")).status_code == 204
    assert [d.name for d in load_settings(service.settings_path).devices] == ["radio", "rot"]
    assert [d.name for d in service.station.devices] == ["radio", "rot"]
