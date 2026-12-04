"""Builds the published ``TrackStatus`` from a tracker's parts."""

from stams.config import TuningMode
from stams.drivers.rotator import AzEl
from stams.predict.propagate import Look
from stams.tracker.radio_step import RadioStep
from stams.tracker.status import TrackOrigin, TrackState, TrackStatus
from stams.tracker.track import Track


def snapshot(  # noqa: PLR0913 - keyword-only parts of the snapshot
    *,
    state: TrackState,
    track: Track | None,
    step: RadioStep | None,
    readback: AzEl | None,
    look: Look | None,
    reason: str | None,
    tuning: TuningMode,
    origin: TrackOrigin,
) -> TrackStatus:
    """Build the published status from the tracker's parts.

    Args:
        state: Current state.
        track: The current or last track, if any.
        step: The radio step of that track, if it tunes radios.
        readback: Last rotator readback in the antenna frame.
        look: Most recent look angles.
        reason: Why the track ended.
        tuning: Tuning mode to report.
        origin: Who started the track.

    Returns:
        The status.
    """
    p = track.p if track is not None else None
    control = track.control if track is not None else None
    plan = track.plan if track is not None else None
    transponder = track.transponder if track is not None else None
    radios = step.radios if step is not None else None
    last = step.last if step is not None else None
    calibration = step.doppler.calibration if step is not None else None
    return TrackStatus(
        state=state,
        norad_id=p.norad_id if p is not None else None,
        name=p.name if p is not None else None,
        aos=p.aos if p is not None else None,
        los=p.los if p is not None else None,
        max_elevation_deg=p.max_elevation_deg if p is not None else None,
        rotator=control.name if control is not None else None,
        path_mode=plan.mode if plan is not None else None,
        crosses_stop=plan.crosses_stop if plan is not None else False,
        commanded=control.commanded if control is not None else None,
        readback=readback,
        look=look,
        command_count=control.command_count if control is not None else 0,
        reason=reason,
        pass_id=track.pass_id if track is not None else None,
        transponder_uuid=transponder.uuid if transponder is not None else None,
        uplink=radios.uplink if radios is not None else None,
        downlink=radios.downlink if radios is not None else None,
        followers=list(radios.followers) if radios is not None else [],
        f_down_sat=last.f_down_sat if last is not None else None,
        f_up_sat=last.f_up_sat if last is not None else None,
        f_down_radio=last.f_down_radio if last is not None else None,
        f_up_radio=last.f_up_radio if last is not None else None,
        retune_count=radios.retune_count if radios is not None else 0,
        tuning=tuning,
        cal_down_hz=calibration.down_hz if calibration is not None else None,
        cal_up_hz=calibration.up_hz if calibration is not None else None,
        origin=origin,
    )
