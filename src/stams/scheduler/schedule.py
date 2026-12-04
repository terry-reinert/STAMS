"""The schedule table: which predicted passes will be tracked, and why not the rest."""

from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from stams.config import SatelliteConfig
from stams.predict.passes import Pass


class ScheduleStatus(StrEnum):
    """The scheduler's decision about one pass."""

    CANDIDATE = "candidate"
    QUEUED = "queued"
    FORCED = "forced"
    SKIPPED = "skipped"
    RUNNING = "running"
    DONE = "done"


PassKey = tuple[int, datetime]


def pass_key(p: Pass) -> PassKey:
    """Identify a pass by its satellite and acquisition time."""
    return (p.norad_id, p.aos)


class ScheduledPass(Pass):
    """A predicted pass with the scheduler's decision about it."""

    status: ScheduleStatus
    reason: str | None = None
    priority: int = 0
    min_elevation_deg: float = 10.0


@dataclass(frozen=True)
class ResolveInput:
    """Everything `resolve` needs to decide the table.

    Attributes:
        passes: Every predicted pass, in any order.
        configs: Satellite settings by catalog number; a missing one is not enabled.
        forced: Passes the operator forced.
        auto: Whether unattended tracking is on.
        lead: Time a pass needs before its AOS to prepare, counted as part of the pass.
        running: The pass the tracker is running now, if any.
        finished: Passes already started once, whether done or aborted.
    """

    passes: Sequence[Pass]
    configs: Mapping[int, SatelliteConfig]
    forced: AbstractSet[PassKey]
    auto: bool
    lead: timedelta
    running: PassKey | None
    finished: AbstractSet[PassKey]


_CONTENDERS = (ScheduleStatus.FORCED, ScheduleStatus.QUEUED)


def overlaps(a: Pass, b: Pass, lead: timedelta) -> bool:
    """Whether two passes compete for the station, counting the lead before each AOS."""
    return a.aos - lead < b.los and b.aos - lead < a.los


def _decided_status(p: Pass, inputs: ResolveInput) -> tuple[ScheduleStatus, str | None] | None:
    """Rules that need no satellite settings: running, finished, untrackable, forced."""
    key = pass_key(p)
    if key == inputs.running:
        return ScheduleStatus.RUNNING, None
    if key in inputs.finished:
        return ScheduleStatus.DONE, None
    if not p.trackable:
        return ScheduleStatus.CANDIDATE, "not trackable"
    if key in inputs.forced:
        return ScheduleStatus.FORCED, None
    return None


def _initial_status(
    p: Pass, config: SatelliteConfig | None, inputs: ResolveInput
) -> tuple[ScheduleStatus, str | None]:
    decided = _decided_status(p, inputs)
    if decided is not None:
        return decided
    if config is None or not config.enabled:
        return ScheduleStatus.CANDIDATE, "not enabled"
    if not inputs.auto:
        return ScheduleStatus.CANDIDATE, "auto off"
    if p.max_elevation_deg < config.min_elevation_deg:
        return ScheduleStatus.CANDIDATE, f"below {config.min_elevation_deg:g}° minimum"
    return ScheduleStatus.QUEUED, None


def _beats(a: ScheduledPass, b: ScheduledPass) -> str | None:
    """The reason `a` wins the station over `b`, or None when `b` wins."""
    a_forced = a.status is ScheduleStatus.FORCED
    b_forced = b.status is ScheduleStatus.FORCED
    a_earlier = (a.aos, a.norad_id) < (b.aos, b.norad_id)
    if a_forced and b_forced:
        return "forced, earlier" if a_earlier else None
    if a_forced != b_forced:
        return "forced" if a_forced else None
    if a.priority != b.priority:
        return f"priority {a.priority} > {b.priority}" if a.priority > b.priority else None
    if a.max_elevation_deg != b.max_elevation_deg:
        if a.max_elevation_deg < b.max_elevation_deg:
            return None
        return f"max elevation {a.max_elevation_deg:.1f}° > {b.max_elevation_deg:.1f}°"
    return "earlier" if a_earlier else None


def _skipped(p: ScheduledPass, winner: str, why: str) -> ScheduledPass:
    return p.model_copy(
        update={"status": ScheduleStatus.SKIPPED, "reason": f"overlaps {winner} ({why})"}
    )


def _running_blocker(
    p: ScheduledPass, running: Sequence[ScheduledPass], lead: timedelta
) -> ScheduledPass | None:
    if p.status is not ScheduleStatus.QUEUED:
        return None
    return next((r for r in running if overlaps(r, p, lead)), None)


def _resolve_overlaps(rows: Sequence[ScheduledPass], lead: timedelta) -> list[ScheduledPass]:
    result = list(rows)
    running = [r for r in rows if r.status is ScheduleStatus.RUNNING]
    winners: list[int] = []
    for i, row in enumerate(rows):
        if row.status not in _CONTENDERS:
            continue
        blocker = _running_blocker(row, running, lead)
        if blocker is not None:
            result[i] = _skipped(row, blocker.name, "running")
            continue
        rivals = [w for w in winners if overlaps(result[w], row, lead)]
        loss = next(((w, why) for w in rivals if (why := _beats(result[w], row))), None)
        if loss is not None:
            result[i] = _skipped(row, result[loss[0]].name, loss[1])
            continue
        for w in rivals:
            result[w] = _skipped(result[w], row.name, _beats(row, result[w]) or "")
        winners = [w for w in winners if w not in rivals]
        winners.append(i)
    return result


def resolve(inputs: ResolveInput) -> list[ScheduledPass]:
    """Decide the status of every pass and settle overlaps between the ones to track.

    Args:
        inputs: Predicted passes, satellite settings, and the operator and tracker state.

    Returns:
        Every pass as a `ScheduledPass`, sorted by AOS and then catalog number.
    """
    rows = []
    for p in sorted(inputs.passes, key=lambda p: (p.aos, p.norad_id)):
        config = inputs.configs.get(p.norad_id)
        status, reason = _initial_status(p, config, inputs)
        rows.append(
            ScheduledPass(
                **p.model_dump(),
                status=status,
                reason=reason,
                priority=config.priority if config else 0,
                min_elevation_deg=config.min_elevation_deg if config else 10.0,
            )
        )
    return _resolve_overlaps(rows, inputs.lead)
