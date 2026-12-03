"""Tests for application construction and lifespan."""

import httpx

from stams.api.app import create_app
from stams.service import Service


async def test_lifespan_leaves_an_already_started_service_running(service: Service) -> None:
    app = create_app(service)
    async with app.router.lifespan_context(app):
        assert service.started
    assert service.started


async def test_unexpected_runtime_error_is_not_reported_as_conflict(service: Service) -> None:
    await service.stop()
    app = create_app(service)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1") as client:
        response = await client.patch("/settings", json={"tick_rate_hz": 2})
    assert response.status_code == 500


async def test_redoc_is_not_served(api: httpx.AsyncClient) -> None:
    assert (await api.get("http://test/redoc")).status_code == 404
