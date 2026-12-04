"""Tests for the schedule routes."""

from typing import Any

import httpx
import pytest

from stams.api.app import create_app
from stams.service import Service

STATUSES = {"candidate", "queued", "forced", "running", "done", "skipped"}


async def table(api: httpx.AsyncClient, service: Service) -> list[dict[str, Any]]:
    """Turn auto on, resolve the table, and return it through the route."""
    assert (await api.patch("/settings", json={"scheduler": {"auto": True}})).status_code == 200
    await service.scheduler.tick()
    response = await api.get("/schedule")
    assert response.status_code == 200
    return response.json()


def force_body(row: dict[str, Any], forced: bool | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"norad_id": row["norad_id"], "aos": row["aos"]}
    if forced is not None:
        body["forced"] = forced
    return body


async def test_get_schedule_lists_rows_sorted(api: httpx.AsyncClient, service: Service) -> None:
    rows = await table(api, service)
    assert rows
    assert {row["status"] for row in rows} <= STATUSES
    assert [row["aos"] for row in rows] == sorted(row["aos"] for row in rows)


async def test_force_then_unforce(api: httpx.AsyncClient, service: Service) -> None:
    rows = await table(api, service)
    row = next(r for r in rows if r["trackable"] and r["status"] == "queued")
    forced = await api.post("/schedule/force", json=force_body(row))
    assert forced.status_code == 200
    assert forced.json()["status"] == "forced"
    withdrawn = await api.post("/schedule/force", json=force_body(row, forced=False))
    assert withdrawn.status_code == 200
    assert withdrawn.json()["status"] == "queued"
    assert withdrawn.json()["reason"] is None


async def test_force_unknown_pass_is_404(api: httpx.AsyncClient, service: Service) -> None:
    await table(api, service)
    response = await api.post(
        "/schedule/force", json={"norad_id": 25544, "aos": "2020-01-01T00:00:00Z"}
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "no such pass"}


async def test_force_untrackable_pass_is_409(api: httpx.AsyncClient, service: Service) -> None:
    rows = await table(api, service)
    row = next(r for r in rows if not r["trackable"])
    response = await api.post("/schedule/force", json=force_body(row))
    assert response.status_code == 409
    assert response.json() == {"detail": "pass is not trackable"}


async def test_force_requires_a_timezone_aware_aos(api: httpx.AsyncClient) -> None:
    response = await api.post(
        "/schedule/force", json={"norad_id": 25544, "aos": "2026-12-02T01:00:00"}
    )
    assert response.status_code == 422


async def test_schedule_without_location_is_409(api: httpx.AsyncClient) -> None:
    assert (await api.patch("/settings", json={"location": None})).status_code == 200
    response = await api.get("/schedule")
    assert response.status_code == 409
    assert response.json() == {"detail": [{"field": "location", "message": "location is not set"}]}


async def test_force_without_location_is_409(api: httpx.AsyncClient) -> None:
    assert (await api.patch("/settings", json={"location": None})).status_code == 200
    response = await api.post(
        "/schedule/force", json={"norad_id": 25544, "aos": "2026-12-02T01:00:00Z"}
    )
    assert response.status_code == 409
    assert response.json() == {"detail": [{"field": "location", "message": "location is not set"}]}


@pytest.mark.parametrize(
    ("path", "method", "has_422"),
    [("/api/v1/schedule", "get", False), ("/api/v1/schedule/force", "post", True)],
)
def test_openapi_lists_422_only_on_force(
    service: Service, path: str, method: str, has_422: bool
) -> None:
    responses = create_app(service).openapi()["paths"][path][method]["responses"]
    assert ("422" in responses) is has_422
    assert "409" in responses
