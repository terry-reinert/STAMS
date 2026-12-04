"""Tests for source status routes and the plugin schema routes."""

from pathlib import Path

import httpx
import pytest

from stams.api.app import create_app
from stams.service import Service
from tests.api.conftest import SETTINGS


@pytest.fixture
def settings_toml() -> str:
    return SETTINGS.replace("enabled = false", "enabled = true")


async def test_sources_lists_statuses(api: httpx.AsyncClient) -> None:
    await api.post("/sources/celestrak/refresh")
    statuses = (await api.get("/sources")).json()
    assert [s["name"] for s in statuses] == ["celestrak"]
    assert statuses[0]["interval_s"] == 7200


async def test_source_refresh_runs_now_and_reports_halt(api: httpx.AsyncClient) -> None:
    response = await api.post("/sources/celestrak/refresh")
    assert response.status_code == 200
    assert response.json()["halted"] is True
    assert response.json()["interval_s"] == 7200


async def test_source_clear_resets_halt(api: httpx.AsyncClient) -> None:
    await api.post("/sources/celestrak/refresh")
    cleared = await api.post("/sources/celestrak/clear")
    assert cleared.status_code == 200
    assert cleared.json()["halted"] is False
    assert (await api.get("/sources")).json()[0]["halted"] is False


async def test_unknown_source_is_404_for_refresh_and_clear(api: httpx.AsyncClient) -> None:
    for action in ("refresh", "clear"):
        response = await api.post(f"/sources/nope/{action}")
        assert response.status_code == 404
        assert "nope" in response.json()["detail"]


async def test_schema_lists_sim_drivers(api: httpx.AsyncClient) -> None:
    body = (await api.get("/schema/drivers")).json()
    assert set(body) == {"radios", "rotators"}
    assert "coverage_mhz" in body["radios"]["sim"]["properties"]
    assert "slew_deg_s" in body["rotators"]["sim"]["properties"]


async def test_schema_lists_sources(api: httpx.AsyncClient) -> None:
    body = (await api.get("/schema/sources")).json()
    assert set(body) == {"element_sources", "transponder_sources"}
    assert "celestrak" in body["element_sources"]
    assert "je9pel" in body["transponder_sources"]
    assert body["element_sources"]["celestrak"]["type"] == "object"


async def test_static_files_served_at_root_when_web_build_exists(
    service: Service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<h1>stams</h1>")
    monkeypatch.setattr("stams.api.app.WEB_DIST", dist)
    transport = httpx.ASGITransport(app=create_app(service))
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        assert "<h1>stams</h1>" in (await client.get("/")).text
        assert (await client.get("/api/v1/sources")).status_code == 200


async def test_sources_lists_the_configured_source_with_its_interval(
    api: httpx.AsyncClient,
) -> None:
    [status] = (await api.get("/sources")).json()
    assert (status["name"], status["interval_s"]) == ("celestrak", 7200)
