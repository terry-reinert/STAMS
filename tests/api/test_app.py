"""Tests for application construction and lifespan."""

from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException, Request

from stams.api.app import _serve_web, create_app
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
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost/api/v1") as client:
        response = await client.patch("/settings", json={"tick_rate_hz": 2})
    assert response.status_code == 500


async def test_redoc_is_not_served(api: httpx.AsyncClient) -> None:
    assert (await api.get("http://localhost/redoc")).status_code == 404


@pytest.fixture
def web_dist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text('<div id="root"></div>')
    (dist / "assets" / "app.js").write_text("console.log(1)")
    (tmp_path / "secret.txt").write_text("nope")
    monkeypatch.setattr("stams.api.app.WEB_DIST", dist)
    return dist


async def test_deep_links_fall_back_to_index(service: Service, web_dist: Path) -> None:
    transport = httpx.ASGITransport(app=create_app(service))
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        assert '<div id="root">' in (await client.get("/station")).text
        assert '<div id="root">' in (await client.get("/satellites/25544")).text
        asset = await client.get("/assets/app.js")
        assert asset.status_code == 200
        assert asset.headers["content-type"].startswith("text/javascript")


async def test_unmatched_api_path_is_404_not_index(service: Service, web_dist: Path) -> None:
    transport = httpx.ASGITransport(app=create_app(service))
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        missing = await client.get("/api/v1/nope")
        assert missing.status_code == 404
        assert missing.json()["detail"] == "Not Found"


SAME_ORIGIN = {"Origin": "http://localhost"}


def _get_request() -> Request:
    return Request({"type": "http", "method": "GET", "headers": []})


async def test_unmatched_api_path_is_404_for_every_method(service: Service, web_dist: Path) -> None:
    transport = httpx.ASGITransport(app=create_app(service))
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", headers=SAME_ORIGIN
    ) as client:
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            missing = await client.request(method, "/api/v1/nope")
            assert (method, missing.status_code) == (method, 404)


async def test_wrong_method_on_a_real_api_route_is_405_with_allow(
    service: Service, web_dist: Path
) -> None:
    transport = httpx.ASGITransport(app=create_app(service))
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", headers=SAME_ORIGIN
    ) as client:
        refused = await client.post("/api/v1/sources")
        assert refused.status_code == 405
        assert "GET" in refused.headers["allow"]


async def test_write_to_a_client_route_is_405_with_allow(service: Service, web_dist: Path) -> None:
    transport = httpx.ASGITransport(app=create_app(service))
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", headers=SAME_ORIGIN
    ) as client:
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            refused = await client.request(method, "/station")
            assert (method, refused.status_code) == (method, 405)
            assert refused.headers["allow"] == "GET, HEAD"


async def test_path_escaping_the_dist_is_404(web_dist: Path) -> None:
    with pytest.raises(HTTPException) as raised:
        await _serve_web(_get_request(), "../secret.txt")
    assert raised.value.status_code == 404


async def test_symlink_out_of_the_dist_is_not_served(web_dist: Path) -> None:
    (web_dist / "assets" / "leak.txt").symlink_to(web_dist.parent / "secret.txt")
    with pytest.raises(HTTPException) as raised:
        await _serve_web(_get_request(), "assets/leak.txt")
    assert raised.value.status_code == 404


async def test_missing_asset_file_is_404_not_index(service: Service, web_dist: Path) -> None:
    transport = httpx.ASGITransport(app=create_app(service))
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        missing = await client.get("/assets/missing.js")
        assert missing.status_code == 404
        assert "text/html" not in missing.headers["content-type"]


async def test_head_on_a_client_route_is_served(service: Service, web_dist: Path) -> None:
    transport = httpx.ASGITransport(app=create_app(service))
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        assert (await client.head("/station")).status_code == 200


async def test_dist_without_index_is_not_built(
    service: Service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "dist").mkdir()
    monkeypatch.setattr("stams.api.app.WEB_DIST", tmp_path / "dist")
    transport = httpx.ASGITransport(app=create_app(service))
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        assert (await client.get("/")).json() == {"api_docs": "/api/docs", "web_ui": "not built"}
        assert (await client.get("/station")).status_code == 404
