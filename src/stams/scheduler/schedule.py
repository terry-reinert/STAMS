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


def _strength(p: ScheduledPass) -> tuple[bool, int, float, datetime, int]:
    """Sort key putting the strongest pass first; forced passes rank by AOS alone."""
    if p.status is ScheduleStatus.FORCED:
        return (False, 0, 0.0, p.aos, p.norad_id)
    return (True, -p.priority, -p.max_elevation_deg, p.aos, p.norad_id)


def _why_wins(winner: ScheduledPass, loser: ScheduledPass) -> str:
    """The first rank criterion that separates a stronger pass from a weaker one."""
    if winner.status is ScheduleStatus.FORCED:
        return "forced, earlier" if loser.status is ScheduleStatus.FORCED else "forced"
    if winner.priority != loser.priority:
        return f"priority {winner.priority} > {loser.priority}"
    if winner.max_elevation_deg != loser.max_elevation_deg:
        return f"max elevation {winner.max_elevation_deg:.1f}° > {loser.max_elevation_deg:.1f}°"
    if winner.aos != loser.aos:
        return "earlier"
    return "lower catalog number"


def _skipped(p: ScheduledPass, winner: str, why: str) -> ScheduledPass:
    return p.model_copy(
        update={"status": ScheduleStatus.SKIPPED, "reason": f"overlaps {winner} ({why})"}
    )


def _running_blocker(
    p: ScheduledPass, running: Sequence[ScheduledPass], inputs: ResolveInput
) -> tuple[ScheduledPass, str] | None:
    """The running pass that keeps ``p`` from being tracked, and why.

    A running pass blocks a queued pass, and a forced pass only when it was forced too;
    a forced pass overlapping a running pass that was not forced preempts it instead.
    """
    if p.status is ScheduleStatus.QUEUED:
        blockers, why = running, "running"
    elif p.status is ScheduleStatus.FORCED:
        blockers, why = [r for r in running if pass_key(r) in inputs.forced], "forced, earlier"
    else:
        return None
    blocker = next((r for r in blockers if overlaps(r, p, inputs.lead)), None)
    return (blocker, why) if blocker is not None else None


def _resolve_overlaps(rows: Sequence[ScheduledPass], inputs: ResolveInput) -> list[ScheduledPass]:
    lead = inputs.lead
    result = list(rows)
    running = [r for r in rows if r.status is ScheduleStatus.RUNNING]
    contenders = []
    for i, row in enumerate(rows):
        blocked = _running_blocker(row, running, inputs)
        if blocked is not None:
            result[i] = _skipped(row, blocked[0].name, blocked[1])
        elif row.status in _CONTENDERS:
            contenders.append(i)
    winners: list[int] = []
    for i in sorted(contenders, key=lambda i: _strength(rows[i])):
        rival = next((w for w in winners if overlaps(rows[w], rows[i], lead)), None)
        if rival is None:
            winners.append(i)
        else:
            result[i] = _skipped(rows[i], rows[rival].name, _why_wins(rows[rival], rows[i]))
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
    return _resolve_overlaps(rows, inputs)
