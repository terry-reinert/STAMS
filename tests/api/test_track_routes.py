"""Tests for the track, preposition, and history routes."""

from datetime import timedelta

import httpx
import pytest

from stams.service import Service
from tests.api.conftest import NOW, SETTINGS

ROTATOR = '[[devices]]\nname = "rot"\ndriver = "sim"\nroles = ["rotator"]\n'
WITHOUT_LOCATION = "[[devices]]" + SETTINGS.split("[[devices]]", 1)[1]
WITHOUT_ROTATOR = SETTINGS.replace(ROTATOR, "")


async def first_iss_aos(api: httpx.AsyncClient) -> str:
    response = await api.get("/passes", params={"hours": 48})
    return next(p["aos"] for p in response.json() if p["norad_id"] == 25544)


async def test_get_track_is_idle_when_nothing_runs(api: httpx.AsyncClient) -> None:
    response = await api.get("/track")
    assert response.status_code == 200
    assert response.json()["state"] == "idle"
    assert response.json()["norad_id"] is None


async def test_post_track_starts_the_first_pass(api: httpx.AsyncClient) -> None:
    aos = await first_iss_aos(api)

    response = await api.post("/track", json={"norad_id": 25544})

    assert response.status_code == 201
    body = response.json()
    assert (body["state"], body["norad_id"], body["rotator"]) == ("armed", 25544, "rot")
    assert body["aos"] == aos
    assert (await api.get("/track")).json()["state"] == "armed"


async def test_post_track_preempt_flag_is_accepted(api: httpx.AsyncClient) -> None:
    aos = await first_iss_aos(api)
    response = await api.post("/track", json={"norad_id": 25544, "aos": aos, "preempt": True})
    assert response.status_code == 201
    assert response.json()["origin"] == "manual"


async def test_post_track_with_aos_selects_that_pass(api: httpx.AsyncClient) -> None:
    aos = await first_iss_aos(api)
    response = await api.post("/track", json={"norad_id": 25544, "aos": aos})
    assert response.status_code == 201
    assert response.json()["aos"] == aos


async def test_rotator_override_naming_a_radio_is_refused_so_track_still_starts(
    api: httpx.AsyncClient,
) -> None:
    satellites = [{"norad_id": 25544, "device_overrides": {"rotator": "radio"}}]
    refused = await api.patch("/settings", json={"satellites": satellites})
    assert refused.status_code == 422
    assert refused.json()["detail"] == [
        {
            "field": "satellites[0].device_overrides.rotator",
            "message": "override for rotator names radio, which lacks that role",
        }
    ]
    response = await api.post("/track", json={"norad_id": 25544})
    assert response.status_code == 201
    assert response.json()["rotator"] == "rot"


async def test_post_track_while_busy_is_409(api: httpx.AsyncClient) -> None:
    await api.post("/track", json={"norad_id": 25544})
    response = await api.post("/track", json={"norad_id": 7530})
    assert response.status_code == 409
    assert response.json() == {"detail": "a track is already running"}


async def test_post_track_unknown_satellite_is_404(api: httpx.AsyncClient) -> None:
    response = await api.post("/track", json={"norad_id": 99999})
    assert response.status_code == 404
    assert response.json() == {"detail": "unknown satellite 99999"}


async def test_post_track_unknown_pass_is_404(api: httpx.AsyncClient) -> None:
    aos = (NOW + timedelta(days=30)).isoformat()
    response = await api.post("/track", json={"norad_id": 25544, "aos": aos})
    assert response.status_code == 404
    assert response.json() == {"detail": f"no pass of 25544 at {NOW + timedelta(days=30)}"}


async def test_post_track_naive_aos_is_422(api: httpx.AsyncClient) -> None:
    response = await api.post("/track", json={"norad_id": 25544, "aos": "2026-12-02T01:00:00"})
    assert response.status_code == 422
    assert response.json()["detail"][0]["field"] == "body.aos"


async def test_post_track_without_norad_id_is_422(api: httpx.AsyncClient) -> None:
    response = await api.post("/track", json={})
    assert response.status_code == 422
    assert response.json()["detail"][0]["field"] == "body.norad_id"


@pytest.mark.parametrize("settings_toml", [WITHOUT_LOCATION])
async def test_post_track_without_location_is_409(api: httpx.AsyncClient) -> None:
    response = await api.post("/track", json={"norad_id": 25544})
    assert response.status_code == 409
    assert response.json()["detail"][0]["field"] == "location"


async def test_delete_track_stops_it_and_is_idempotent(api: httpx.AsyncClient) -> None:
    await api.post("/track", json={"norad_id": 25544})

    first = await api.delete("/track")
    second = await api.delete("/track")

    assert (first.status_code, second.status_code) == (204, 204)
    status = (await api.get("/track")).json()
    assert (status["state"], status["reason"]) == ("aborted", "stopped by operator")


async def test_delete_track_without_a_track_is_204(api: httpx.AsyncClient) -> None:
    response = await api.delete("/track")
    assert response.status_code == 204
    assert (await api.get("/track")).json()["state"] == "idle"


async def test_preposition_returns_the_commanded_position(api: httpx.AsyncClient) -> None:
    response = await api.post("/track/preposition", json={"norad_id": 25544})
    assert response.status_code == 200
    assert set(response.json()) == {"azimuth_deg", "elevation_deg"}
    assert response.json()["elevation_deg"] == 0
    assert (await api.get("/track")).json()["state"] == "idle"


async def test_preposition_while_busy_is_409(api: httpx.AsyncClient) -> None:
    await api.post("/track", json={"norad_id": 25544})
    response = await api.post("/track/preposition", json={"norad_id": 7530})
    assert response.status_code == 409
    assert response.json() == {"detail": "a track is already running"}


async def test_preposition_unknown_satellite_is_404(api: httpx.AsyncClient) -> None:
    response = await api.post("/track/preposition", json={"norad_id": 99999})
    assert response.status_code == 404
    assert response.json() == {"detail": "unknown satellite 99999"}


async def test_preposition_unknown_pass_is_404(api: httpx.AsyncClient) -> None:
    aos = NOW + timedelta(days=30)
    response = await api.post(
        "/track/preposition", json={"norad_id": 25544, "aos": aos.isoformat()}
    )
    assert response.status_code == 404
    assert response.json() == {"detail": f"no pass of 25544 at {aos}"}


@pytest.mark.parametrize("settings_toml", [WITHOUT_LOCATION])
async def test_preposition_without_location_is_409(api: httpx.AsyncClient) -> None:
    response = await api.post("/track/preposition", json={"norad_id": 25544})
    assert response.status_code == 409
    assert response.json()["detail"][0]["field"] == "location"


async def test_an_internal_key_error_is_not_a_404(
    api: httpx.AsyncClient, service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*args: object, **kwargs: object) -> None:
        raise KeyError("internal")

    monkeypatch.setattr(service.tracker, "start", broken)
    with pytest.raises(KeyError, match="internal"):
        await api.post("/track", json={"norad_id": 25544})


@pytest.mark.parametrize("settings_toml", [WITHOUT_ROTATOR])
async def test_preposition_without_a_rotator_is_422(api: httpx.AsyncClient) -> None:
    response = await api.post("/track/preposition", json={"norad_id": 25544})
    assert response.status_code == 422
    assert response.json() == {
        "detail": [{"field": "body.norad_id", "message": "no rotator for satellite"}]
    }


async def test_history_lists_tracked_passes_newest_first(api: httpx.AsyncClient) -> None:
    await api.post("/track", json={"norad_id": 25544})
    await api.delete("/track")
    await api.post("/track", json={"norad_id": 7530})
    await api.delete("/track")

    response = await api.get("/history")

    assert response.status_code == 200
    rows = response.json()
    assert [r["norad_id"] for r in rows] == [7530, 25544]
    assert rows[0]["outcome"] == "aborted"
    assert rows[0]["outcome_reason"] == "stopped by operator"
    limited = await api.get("/history", params={"limit": 1})
    assert [r["norad_id"] for r in limited.json()] == [7530]


async def test_history_is_empty_before_any_track(api: httpx.AsyncClient) -> None:
    response = await api.get("/history")
    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.parametrize("limit", [0, 501])
async def test_history_limit_outside_1_to_500_is_422(api: httpx.AsyncClient, limit: int) -> None:
    response = await api.get("/history", params={"limit": limit})
    assert response.status_code == 422
    assert response.json()["detail"][0]["field"] == "query.limit"


async def test_post_track_with_a_transponder_works_it(api: httpx.AsyncClient) -> None:
    response = await api.post("/track", json={"norad_id": 25544, "transponder": "t-1"})
    assert response.status_code == 201
    body = response.json()
    assert (body["transponder_uuid"], body["downlink"], body["uplink"]) == ("t-1", "radio", "radio")


async def test_post_track_with_an_unknown_transponder_is_404(api: httpx.AsyncClient) -> None:
    response = await api.post("/track", json={"norad_id": 25544, "transponder": "nope"})
    assert response.status_code == 404
    assert response.json() == {"detail": "no transponder nope for satellite 25544"}
    assert (await api.get("/track")).json()["state"] == "idle"


async def test_patch_dial_returns_the_track_status(api: httpx.AsyncClient) -> None:
    await api.post("/track", json={"norad_id": 25544, "transponder": "t-1"})
    response = await api.patch("/track/dial", json={"f_down_sat_hz": 435_801_000})
    assert response.status_code == 200
    assert (response.json()["state"], response.json()["transponder_uuid"]) == ("armed", "t-1")


async def test_patch_calibration_persists_and_returns_the_track_status(
    api: httpx.AsyncClient, service: Service
) -> None:
    await api.post("/track", json={"norad_id": 25544, "transponder": "t-1"})
    response = await api.patch("/track/calibration", json={"cal_down_hz": 700, "cal_up_hz": -600})
    assert response.status_code == 200
    assert response.json()["transponder_uuid"] == "t-1"
    iss = next(s for s in service.settings.satellites if s.norad_id == 25544)
    assert [(o.uuid, o.cal_down_hz, o.cal_up_hz) for o in iss.transponders] == [("t-1", 700, -600)]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/track/dial", {"f_down_sat_hz": 435_801_000}),
        ("/track/calibration", {"cal_down_hz": 700, "cal_up_hz": -600}),
    ],
)
async def test_patch_tuning_without_a_track_is_409(
    api: httpx.AsyncClient, path: str, body: dict[str, int]
) -> None:
    response = await api.patch(path, json=body)
    assert response.status_code == 409
    assert response.json() == {"detail": "no track is running"}


@pytest.mark.parametrize(
    ("path", "body", "field"),
    [
        ("/track/dial", {}, "body.f_down_sat_hz"),
        ("/track/dial", {"f_down_sat_hz": "high"}, "body.f_down_sat_hz"),
        ("/track/calibration", {"cal_down_hz": 700}, "body.cal_up_hz"),
        ("/track/calibration", {"cal_down_hz": 1.5, "cal_up_hz": 0}, "body.cal_down_hz"),
        ("/track/dial", {"f_down_sat_hz": 0}, "body.f_down_sat_hz"),
        ("/track/dial", {"f_down_sat_hz": -435_800_000}, "body.f_down_sat_hz"),
        ("/track/dial", {"f_down_sat_hz": 435_850_001}, "body.f_down_sat_hz"),
        ("/track/dial", {"f_down_sat_hz": 435_749_999}, "body.f_down_sat_hz"),
        ("/track/calibration", {"cal_down_hz": 50_001, "cal_up_hz": 0}, "body.cal_down_hz"),
        ("/track/calibration", {"cal_down_hz": 0, "cal_up_hz": -50_001}, "body.cal_up_hz"),
    ],
)
async def test_patch_tuning_with_a_bad_body_is_422(
    api: httpx.AsyncClient, path: str, body: dict[str, object], field: str
) -> None:
    await api.post("/track", json={"norad_id": 25544, "transponder": "t-1"})
    response = await api.patch(path, json=body)
    assert response.status_code == 422
    assert [e["field"] for e in response.json()["detail"]] == [field]


async def test_dial_outside_the_transponder_names_the_downlink(api: httpx.AsyncClient) -> None:
    await api.post("/track", json={"norad_id": 25544, "transponder": "t-1"})
    response = await api.patch("/track/dial", json={"f_down_sat_hz": 436_000_000})
    assert response.status_code == 422
    assert response.json()["detail"] == [
        {
            "field": "body.f_down_sat_hz",
            "message": "436000000 Hz is more than 50000 Hz outside the transponder's "
            "downlink of 435800000 to 435800000 Hz",
        }
    ]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/track/dial", {"f_down_sat_hz": 435_850_000}),
        ("/track/dial", {"f_down_sat_hz": 435_750_000}),
        ("/track/calibration", {"cal_down_hz": 50_000, "cal_up_hz": -50_000}),
    ],
)
async def test_patch_tuning_at_the_limits_is_accepted(
    api: httpx.AsyncClient, path: str, body: dict[str, int]
) -> None:
    await api.post("/track", json={"norad_id": 25544, "transponder": "t-1"})
    response = await api.patch(path, json=body)
    assert response.status_code == 200


async def test_track_status_carries_calibration(api: httpx.AsyncClient) -> None:
    await api.post("/track", json={"norad_id": 25544})
    body = (await api.get("/track")).json()
    assert body["cal_down_hz"] == 0
    assert body["cal_up_hz"] == 0
    await api.patch("/track/calibration", json={"cal_down_hz": 150, "cal_up_hz": -40})
    body = (await api.get("/track")).json()
    assert (body["cal_down_hz"], body["cal_up_hz"]) == (150, -40)


async def test_idle_status_has_no_calibration(api: httpx.AsyncClient) -> None:
    body = (await api.get("/track")).json()
    assert body["cal_down_hz"] is None
    assert body["cal_up_hz"] is None
