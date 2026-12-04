"""Fixtures that run the HTTP API against a started service with simulated devices."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from stams.api.app import create_app
from stams.catalog.omm import parse_omm_csv
from stams.service import Service
from tests.catalog.test_store import make_transponder
from tests.fake_sleep import ParkTickSleep
from tests.service_factory import parked_service

CSV = Path(__file__).parent.parent / "fixtures" / "celestrak_amateur_sample.csv"
FETCHED = datetime(2026, 12, 1, 20, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 2, 0, 0, tzinfo=UTC)
SETTINGS = """
[location]
name = "Boulder"
latitude = 40.015
longitude = -105.27
elevation_m = 1655.0

[[devices]]
name = "radio"
driver = "sim"
roles = ["uplink", "downlink"]

[[devices]]
name = "rot"
driver = "sim"
roles = ["rotator"]

[[satellites]]
norad_id = 25544

[[satellites]]
norad_id = 7530

[[satellites]]
norad_id = 27607
enabled = false

[[sources]]
name = "celestrak"
enabled = false
"""


def refuse(request: httpx.Request) -> httpx.Response:
    return httpx.Response(429)


@pytest.fixture(autouse=True)
def no_web_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hide any local web build so tests see one only when a fixture provides it."""
    monkeypatch.setattr("stams.api.app.WEB_DIST", tmp_path / "no-web-build")


@pytest.fixture
def settings_toml() -> str:
    return SETTINGS


@pytest.fixture
async def service(tmp_path: Path, settings_toml: str) -> AsyncIterator[Service]:
    (tmp_path / "stams.toml").write_text(settings_toml)
    async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as http:
        svc = parked_service(
            tmp_path, http_client=http, now=lambda: NOW, tracker_sleep=ParkTickSleep()
        )
        await svc.start()
        try:
            elements, _ = parse_omm_csv(CSV.read_text(), "fixture", FETCHED)
            await svc.store.upsert_elements(elements, source="fixture")
            await svc.store.upsert_transponders([make_transponder()], source="catalog-a")
            yield svc
        finally:
            await svc.stop()


@pytest.fixture
async def api(service: Service) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=create_app(service))
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost/api/v1") as client:
        yield client
