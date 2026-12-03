"""Tests for the settings routes."""

import httpx

from stams.service import Service


async def test_get_settings(api: httpx.AsyncClient) -> None:
    body = (await api.get("/settings")).json()
    assert body["location"]["name"] == "Boulder"
    assert body["ptt_policy"] == "never"


async def test_settings_patch_merges_and_returns_settings(
    api: httpx.AsyncClient, service: Service
) -> None:
    response = await api.patch("/settings", json={"location": {"latitude": 41.0}})
    assert response.status_code == 200
    assert response.json()["location"]["latitude"] == 41.0
    assert response.json()["location"]["name"] == "Boulder"
    assert service.settings.location is not None
    assert service.settings.location.latitude == 41.0


async def test_settings_patch_invalid_latitude_422(api: httpx.AsyncClient) -> None:
    response = await api.patch("/settings", json={"location": {"latitude": 95}})
    assert response.status_code == 422
    [error] = response.json()["detail"]
    assert error["field"] == "location.latitude"
    assert error["message"]


async def test_settings_patch_non_object_body_is_validation_422(api: httpx.AsyncClient) -> None:
    response = await api.patch("/settings", json=[1])
    assert response.status_code == 422
    [error] = response.json()["detail"]
    assert error["field"] == "body"
    assert error["message"]
