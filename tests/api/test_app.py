"""Tests for application construction and lifespan."""

import httpx

from stams.api.app import create_app
from stams.service import Service


async def test_lifespan_leaves_an_already_started_service_running(service: Service) -> None:
    app = create_app(service)
    async with app.router.lifespan_context(app):
        assert service.started
    assert service.started


async def test_runtime_error_maps_to_409(service: Service) -> None:
    await service.stop()
    transport = httpx.ASGITransport(app=create_app(service))
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1") as client:
        response = await client.patch("/settings", json={"tick_rate_hz": 2})
    assert response.status_code == 409
    assert "not started" in response.json()["detail"]
