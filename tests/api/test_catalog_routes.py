"""Tests for satellite and pass routes."""

import math

import httpx
import pytest

from stams.config import load_settings
from stams.service import Service


async def test_list_satellites_filters_enabled(api: httpx.AsyncClient) -> None:
    everything = (await api.get("/satellites")).json()
    enabled = (await api.get("/satellites", params={"enabled_only": True})).json()
    assert {s["norad_id"] for s in everything} >= {25544, 7530, 27607}
    assert {s["norad_id"] for s in enabled} == {25544, 7530}


async def test_list_satellites_query_matches_name(api: httpx.AsyncClient) -> None:
    found = (await api.get("/satellites", params={"query": "iss"})).json()
    assert [s["norad_id"] for s in found] == [25544]
    assert found[0]["name"] == "ISS (ZARYA)"
    assert found[0]["epoch"].startswith("2026-12-01")
    assert found[0]["trackable"] is True
    assert found[0]["config"]["norad_id"] == 25544
    assert found[0]["transponders"][0]["uuid"] == "t-1"


async def test_get_satellite_and_unknown_is_404(api: httpx.AsyncClient) -> None:
    assert (await api.get("/satellites/7530")).json()["name"] == "AO-7"
    missing = await api.get("/satellites/99999")
    assert missing.status_code == 404
    assert "99999" in missing.json()["detail"]


async def test_passes_endpoint_returns_sorted(api: httpx.AsyncClient) -> None:
    response = await api.get("/passes", params={"hours": 24})
    assert response.status_code == 200
    passes = response.json()
    assert {p["norad_id"] for p in passes} == {25544, 7530}
    assert [p["aos"] for p in passes] == sorted(p["aos"] for p in passes)


async def test_passes_min_elevation_filters_and_hours_bounds_window(
    api: httpx.AsyncClient,
) -> None:
    everything = (await api.get("/passes", params={"hours": 24})).json()
    cutoff = sorted(p["max_elevation_deg"] for p in everything)[len(everything) // 2]
    filtered = (await api.get("/passes", params={"hours": 24, "min_elevation": cutoff})).json()
    assert 0 < len(filtered) < len(everything)
    assert all(p["max_elevation_deg"] >= cutoff for p in filtered)
    short = (await api.get("/passes", params={"hours": 1})).json()
    assert len(short) < len(everything)


async def test_passes_rejects_non_positive_hours(api: httpx.AsyncClient) -> None:
    assert (await api.get("/passes", params={"hours": 0})).status_code == 422


async def test_patch_satellite_persists_to_toml(api: httpx.AsyncClient, service: Service) -> None:
    response = await api.patch("/satellites/7530", json={"enabled": False, "priority": 5})
    assert response.status_code == 200
    assert response.json()["enabled"] is False
    saved = {c.norad_id: c for c in load_settings(service._settings_path).satellites}
    assert (saved[7530].enabled, saved[7530].priority) == (False, 5)
    assert saved[25544].enabled is True


async def test_patch_satellite_creates_config_when_absent(
    api: httpx.AsyncClient, service: Service
) -> None:
    response = await api.patch("/satellites/43017", json={"min_elevation_deg": 20})
    assert response.status_code == 200
    assert response.json()["config"]["min_elevation_deg"] == 20
    assert any(c.norad_id == 43017 for c in service.settings.satellites)


async def test_patch_satellite_cannot_change_norad_id(api: httpx.AsyncClient) -> None:
    response = await api.patch("/satellites/7530", json={"norad_id": 1})
    assert response.status_code == 422
    assert response.json()["detail"][0]["field"] == "norad_id"


async def test_patch_satellite_unknown_key_422_names_field(api: httpx.AsyncClient) -> None:
    response = await api.patch("/satellites/7530", json={"bogus": 1})
    assert response.status_code == 422
    assert "bogus" in response.json()["detail"][0]["field"]


async def test_root_points_at_api_docs_without_web_build(api: httpx.AsyncClient) -> None:
    response = await api.get("http://localhost/")
    assert response.json() == {"api_docs": "/api/docs", "web_ui": "not built"}
    assert (await api.get("http://localhost/api/docs")).status_code == 200
    assert (await api.get("http://localhost/api/openapi.json")).status_code == 200


@pytest.mark.parametrize("settings_toml", ['ptt_policy = "never"\n'])
async def test_passes_before_location_is_set_is_409_naming_location(
    api: httpx.AsyncClient,
) -> None:
    response = await api.get("/passes")
    assert response.status_code == 409
    assert response.json() == {"detail": [{"field": "location", "message": "location is not set"}]}


async def test_pass_path_samples_the_pass(api: httpx.AsyncClient) -> None:
    first = (await api.get("/passes", params={"hours": 48})).json()[0]
    response = await api.get(
        f"/passes/{first['norad_id']}/path", params={"aos": first["aos"], "step_s": 30}
    )
    assert response.status_code == 200
    looks = response.json()
    assert looks[0]["time"] == first["aos"]
    assert looks[-1]["time"] == first["los"]
    assert all(look["elevation_deg"] >= -1 for look in looks)
    assert len(looks) == 1 + math.ceil(first["duration_s"] / 30)


async def test_pass_path_unknown_satellite_is_404(api: httpx.AsyncClient) -> None:
    assert (await api.get("/passes/1/path")).status_code == 404


async def test_pass_path_step_bounds(api: httpx.AsyncClient) -> None:
    assert (await api.get("/passes/25544/path", params={"step_s": 0})).status_code == 422
    assert (await api.get("/passes/25544/path", params={"step_s": 61})).status_code == 422


@pytest.mark.parametrize("settings_toml", ['ptt_policy = "never"\n'])
async def test_pass_path_without_location_is_409_naming_location(
    api: httpx.AsyncClient,
) -> None:
    response = await api.get("/passes/25544/path")
    assert response.status_code == 409
    assert response.json()["detail"][0]["field"] == "location"
