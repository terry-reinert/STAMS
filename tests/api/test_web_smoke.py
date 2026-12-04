"""Smoke test of the real built web UI served by the API."""

import re

import httpx
import pytest

from stams.api.app import WEB_DIST, create_app
from stams.service import Service

pytestmark = pytest.mark.skipif(not (WEB_DIST / "index.html").exists(), reason="web UI not built")


@pytest.fixture(autouse=True)
def no_web_build() -> None:
    """Shadow the conftest fixture so the real build stays visible."""


async def test_built_ui_is_served_with_its_assets(service: Service) -> None:
    transport = httpx.ASGITransport(app=create_app(service))
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        index = (await client.get("/")).text
        assert '<div id="root">' in index
        scripts = re.findall(r'src="(/assets/[^"]+\.js)"', index)
        assert scripts
        asset = await client.get(scripts[0])
        assert asset.status_code == 200
        assert "STAMS" in asset.text
        assert '<div id="root">' in (await client.get("/log")).text
