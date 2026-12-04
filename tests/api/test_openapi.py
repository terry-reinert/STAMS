import json

from stams.api.app import create_app
from stams.service import Service

ROUTES_WITHOUT_EXPLICIT_422 = [
    ("get", "/api/v1/satellites"),
    ("get", "/api/v1/satellites/{norad_id}"),
    ("get", "/api/v1/passes"),
    ("delete", "/api/v1/devices/{name}"),
    ("post", "/api/v1/devices/{name}/test"),
    ("get", "/api/v1/roles/selection/{norad_id}"),
    ("post", "/api/v1/sources/{name}/refresh"),
    ("post", "/api/v1/sources/{name}/clear"),
    ("post", "/api/v1/decoders/{name}/test"),
]


def test_openapi_documents_422_as_error_out_everywhere(service: Service) -> None:
    schema = create_app(service).openapi()
    assert "HTTPValidationError" not in json.dumps(schema["paths"])
    for method, path in ROUTES_WITHOUT_EXPLICIT_422:
        ref = schema["paths"][path][method]["responses"]["422"]["content"]["application/json"]
        assert ref["schema"]["$ref"].endswith("/ErrorOut")


def test_openapi_documents_the_track_and_history_routes(service: Service) -> None:
    paths = create_app(service).openapi()["paths"]
    assert set(paths["/api/v1/track"]) == {"get", "post", "delete"}
    assert set(paths["/api/v1/track/preposition"]) == {"post"}
    assert set(paths["/api/v1/history"]) == {"get"}
    assert set(paths["/api/v1/track/dial"]) == {"patch"}
    assert set(paths["/api/v1/track/calibration"]) == {"patch"}
    assert paths["/api/v1/track"]["post"]["tags"] == ["track"]
    assert {"201", "404", "409", "422"} <= set(paths["/api/v1/track"]["post"]["responses"])
    assert "204" in paths["/api/v1/track"]["delete"]["responses"]
    documented = [
        ("/api/v1/track", "post", ["404", "409", "422"]),
        ("/api/v1/track/preposition", "post", ["404", "409", "422"]),
        ("/api/v1/history", "get", ["422"]),
        ("/api/v1/track/dial", "patch", ["409", "422"]),
        ("/api/v1/track/calibration", "patch", ["409", "422"]),
    ]
    for path, method, codes in documented:
        responses = paths[path][method]["responses"]
        for code in codes:
            schema = responses[code]["content"]["application/json"]["schema"]
            assert schema["$ref"].endswith("/ErrorOut"), (path, method, code)


def test_openapi_documents_422_only_on_routes_that_take_input(service: Service) -> None:
    paths = create_app(service).openapi()["paths"]
    assert "422" not in paths["/api/v1/settings"]["get"]["responses"]
    assert "422" in paths["/api/v1/settings"]["patch"]["responses"]
    assert "422" in paths["/api/v1/devices/{name}"]["delete"]["responses"]


def test_openapi_documents_the_telemetry_routes(service: Service) -> None:
    paths = create_app(service).openapi()["paths"]
    assert "422" in paths["/api/v1/telemetry"]["get"]["responses"]
    assert "422" not in paths["/api/v1/decoders"]["get"]["responses"]
    assert paths["/api/v1/telemetry"]["get"]["tags"] == ["telemetry"]
    assert {"200", "404", "422"} <= set(paths["/api/v1/decoders/{name}/test"]["post"]["responses"])
