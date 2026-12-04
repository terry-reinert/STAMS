"""Pass schedule routes."""

from fastapi import APIRouter
from pydantic import AwareDatetime, BaseModel

from stams.api.deps import ServiceDep
from stams.api.schemas import error_responses
from stams.scheduler.schedule import ScheduledPass

router = APIRouter(tags=["schedule"])


class ForceRequest(BaseModel):
    """Force a pass to be tracked, or withdraw that.

    Attributes:
        norad_id: Satellite catalog number.
        aos: Acquisition of signal of the pass, matched within one second.
        forced: True to force the pass, False to withdraw the force.
    """

    norad_id: int
    aos: AwareDatetime
    forced: bool = True


@router.get("/schedule", responses=error_responses(409))
async def get_schedule(service: ServiceDep) -> list[ScheduledPass]:
    """List the predicted passes with the scheduler's decision about each, sorted by AOS.

    Answers 409 naming ``location`` while the station location is not set.
    """
    return service.schedule()


@router.post("/schedule/force", responses=error_responses(404, 409))
async def force_pass(service: ServiceDep, request: ForceRequest) -> ScheduledPass:
    """Force a pass to be tracked, or withdraw the force.

    Answers 404 when no pass of the table matches, and 409 when the pass is not
    trackable, already started, over, or skipped for good.
    """
    return await service.force_pass(request.norad_id, request.aos, request.forced)
