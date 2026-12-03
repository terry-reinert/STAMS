"""Shared route dependencies."""

from typing import Annotated

from fastapi import Depends, HTTPException, Request

from stams.service import Service
from stams.station.supervisor import DeviceSupervisor


def get_service(request: Request) -> Service:
    """Return the service the application was created with."""
    service: Service = request.app.state.service
    return service


ServiceDep = Annotated[Service, Depends(get_service)]


def supervisor_or_404(service: Service, name: str) -> DeviceSupervisor:
    """Return the named device's supervisor.

    Raises:
        HTTPException: 404 when no device has that name.
    """
    try:
        return service.station.supervisor(name)
    except KeyError as err:
        raise HTTPException(status_code=404, detail=str(err.args[0])) from err
