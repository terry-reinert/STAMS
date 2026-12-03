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
]


def test_openapi_documents_422_as_error_out_everywhere(service: Service) -> None:
    schema = create_app(service).openapi()
    assert "HTTPValidationError" not in json.dumps(schema["paths"])
    for method, path in ROUTES_WITHOUT_EXPLICIT_422:
        ref = schema["paths"][path][method]["responses"]["422"]["content"]["application/json"]
        assert ref["schema"]["$ref"].endswith("/ErrorOut")
