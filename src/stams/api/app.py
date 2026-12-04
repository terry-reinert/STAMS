"""FastAPI application exposing the service under ``/api/v1``."""

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from typing import Any, cast

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from starlette.routing import Match

import stams
from stams.api import (
    routes_catalog,
    routes_events,
    routes_schedule,
    routes_settings,
    routes_sources,
    routes_station,
    routes_telemetry,
    routes_track,
)
from stams.api.origin import OriginGuard, allowed_host_names
from stams.api.schemas import error_responses
from stams.drivers.errors import CommandRejected
from stams.errors import ConfigError, FieldError, field_path
from stams.predict.observer import LocationUnset
from stams.scheduler.scheduler import PassNotInTable, ScheduleRejected
from stams.service import PassNotFound, Service, TransponderNotFound
from stams.station.station import PttForbidden
from stams.station.supervisor import DeviceUnavailable
from stams.tracker.status import TrackBusy, TrackIdle

_LOG = logging.getLogger("stams.api")

WEB_DIST = Path(stams.__file__).parent / "web" / "dist"
API_PREFIX = "/api/v1"
_ALL_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
_READ_METHODS = {"GET", "HEAD"}


def _error(status: int, detail: object) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": detail})


async def _config_error(request: Request, exc: Exception) -> JSONResponse:
    error = cast(ConfigError, exc)
    return _field_errors(*error.errors)


def _field_errors(*errors: FieldError) -> JSONResponse:
    return _error(422, [e.model_dump() for e in errors])


def _request_field(error: Any) -> str:
    """Name the field of a request error; a malformed JSON body is located by character offset."""
    if error["type"] == "json_invalid":
        return "body"
    return field_path(error["loc"])


async def _invalid_request(request: Request, exc: Exception) -> JSONResponse:
    error = cast(RequestValidationError, exc)
    return _field_errors(
        *(FieldError(field=_request_field(e), message=e["msg"]) for e in error.errors())
    )


async def _rejected(request: Request, exc: Exception) -> JSONResponse:
    field = cast(CommandRejected, exc).field or "body"
    return _field_errors(FieldError(field=field, message=str(exc)))


async def _ptt_forbidden(request: Request, exc: Exception) -> JSONResponse:
    return _error(403, "ptt_policy is never")


async def _not_found(request: Request, exc: Exception) -> JSONResponse:
    return _error(404, str(exc))


async def _conflict(request: Request, exc: Exception) -> JSONResponse:
    return _error(409, str(exc))


async def _location_unset(request: Request, exc: Exception) -> JSONResponse:
    return _error(409, [FieldError(field="location", message=str(exc)).model_dump()])


def create_app(service: Service, bind_host: str = "127.0.0.1") -> FastAPI:
    """Build the HTTP and WebSocket application around ``service``.

    The lifespan starts the service unless it is already started, and stops it on
    shutdown only when it started it.

    Args:
        service: The service every route reads from.
        bind_host: Host the server listens on; it, loopback, and ``server.allowed_hosts``
            are the hosts a request may name, and a wildcard bind with no
            ``allowed_hosts`` accepts any.

    Returns:
        The application; API docs are at ``/api/docs``.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        owns = not service.started
        if owns:
            await service.start()
        try:
            yield
        finally:
            if owns:
                await service.stop()

    app = FastAPI(
        title="STAMS",
        version=stams.__version__,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.service = service
    app.add_middleware(
        OriginGuard,
        allowed_hosts=lambda: allowed_host_names(bind_host, service.settings.server.allowed_hosts),
    )
    app.add_exception_handler(ConfigError, _config_error)
    app.add_exception_handler(PttForbidden, _ptt_forbidden)
    app.add_exception_handler(DeviceUnavailable, _conflict)
    app.add_exception_handler(LocationUnset, _location_unset)
    app.add_exception_handler(TrackBusy, _conflict)
    app.add_exception_handler(TrackIdle, _conflict)
    app.add_exception_handler(PassNotFound, _not_found)
    app.add_exception_handler(ScheduleRejected, _conflict)
    app.add_exception_handler(PassNotInTable, _not_found)
    app.add_exception_handler(TransponderNotFound, _not_found)
    app.add_exception_handler(RequestValidationError, _invalid_request)
    app.add_exception_handler(CommandRejected, _rejected)
    modules = (
        routes_catalog,
        routes_station,
        routes_track,
        routes_schedule,
        routes_sources,
        routes_settings,
        routes_telemetry,
        routes_events,
    )
    for module in modules:
        app.include_router(module.router, prefix=API_PREFIX, responses=error_responses(422))
    _narrow_422_in_openapi(app)
    _mount_root(app)
    return app


def _narrow_422_in_openapi(app: FastAPI) -> None:
    """Drop the 422 response from operations that take no parameters and no body."""
    generate = app.openapi

    def openapi() -> dict[str, Any]:
        narrowed = app.openapi_schema is not None
        schema = generate()
        if not narrowed:
            for operations in schema["paths"].values():
                for operation in operations.values():
                    if "parameters" not in operation and "requestBody" not in operation:
                        operation["responses"].pop("422", None)
        return schema

    app.openapi = openapi


def web_built() -> bool:
    """Return True when the web build is present, judged by its ``index.html``."""
    return (WEB_DIST / "index.html").is_file()


def _mount_root(app: FastAPI) -> None:
    if web_built():
        app.add_api_route("/{path:path}", _serve_web, methods=_ALL_METHODS, include_in_schema=False)
        return

    @app.get("/", include_in_schema=False)
    async def root() -> dict[str, str]:
        return {"api_docs": "/api/docs", "web_ui": "not built"}


def _api_miss(request: Request) -> HTTPException:
    """Return 405 listing the methods that would match the path, else 404."""
    routes = [
        r for r in request.app.router.routes if getattr(r, "endpoint", None) is not _serve_web
    ]
    allowed = [
        method
        for method in _ALL_METHODS
        if any(r.matches({**request.scope, "method": method})[0] == Match.FULL for r in routes)
    ]
    if not allowed:
        return HTTPException(status_code=404)
    return HTTPException(status_code=405, headers={"Allow": ", ".join(allowed)})


async def _serve_web(request: Request, path: str) -> FileResponse:
    """Answer a file of the web build, else ``index.html`` so client-side routes load.

    Only extensionless paths fall back to ``index.html``; a missing file with an
    extension is a 404, so a stale page never loads HTML as a script.

    Raises:
        HTTPException: 405 for a path under ``api/`` that matches a route only by path,
            404 for one that matches no route, whatever the method; 404 for a missing or
            out-of-build file; 405 for any other method than GET or HEAD on a client route.
    """
    if path == "api" or path.startswith("api/"):
        raise _api_miss(request)
    if request.method not in _READ_METHODS:
        raise HTTPException(status_code=405, headers={"Allow": "GET, HEAD"})
    root = WEB_DIST.resolve()
    candidate = (root / path).resolve()
    if candidate.is_file() and candidate.is_relative_to(root):
        return FileResponse(candidate)
    if PurePosixPath(path).suffix:
        raise HTTPException(status_code=404)
    return FileResponse(root / "index.html")
