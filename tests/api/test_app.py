"""Tests for application construction and lifespan."""

from pathlib import Path

import httpx
import pytest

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
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1") as client:
        response = await client.patch("/settings", json={"tick_rate_hz": 2})
    assert response.status_code == 500


async def test_redoc_is_not_served(api: httpx.AsyncClient) -> None:
    assert (await api.get("http://test/redoc")).status_code == 404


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
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert '<div id="root">' in (await client.get("/station")).text
        assert '<div id="root">' in (await client.get("/satellites/25544")).text
        asset = await client.get("/assets/app.js")
        assert asset.status_code == 200
        assert asset.headers["content-type"].startswith("text/javascript")


async def test_api_404_and_dist_escape_are_not_index(service: Service, web_dist: Path) -> None:
    transport = httpx.ASGITransport(app=create_app(service))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        missing = await client.get("/api/v1/nope")
        assert missing.status_code == 404
        assert missing.json()["detail"] == "Not Found"


async def test_path_escaping_the_dist_answers_index(web_dist: Path) -> None:
    response = await _serve_web("../secret.txt")
    assert Path(response.path) == web_dist.resolve() / "index.html"


async def test_symlink_out_of_the_dist_is_not_served(web_dist: Path) -> None:
    (web_dist / "assets" / "leak.txt").symlink_to(web_dist.parent / "secret.txt")
    response = await _serve_web("assets/leak.txt")
    assert Path(response.path) == web_dist.resolve() / "index.html"
