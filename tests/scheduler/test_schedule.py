from datetime import UTC, datetime, timedelta

from stams.config import SatelliteConfig
from stams.predict.passes import Pass
from stams.scheduler.schedule import (
    PassKey,
    ResolveInput,
    ScheduledPass,
    ScheduleStatus,
    pass_key,
    resolve,
)

T0 = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
S = ScheduleStatus


def make_pass(  # noqa: PLR0913, PLR0917 - mirrors the brief's helper signature
    norad_id: int,
    name: str,
    aos: datetime,
    minutes: float,
    max_el: float,
    trackable: bool = True,
) -> Pass:
    los = aos + timedelta(minutes=minutes)
    return Pass(
        norad_id=norad_id,
        name=name,
        aos=aos,
        aos_azimuth_deg=10.0,
        max_time=aos + (los - aos) / 2,
        max_elevation_deg=max_el,
        max_azimuth_deg=90.0,
        los=los,
        los_azimuth_deg=170.0,
        duration_s=minutes * 60,
        stale=False,
        trackable=trackable,
        transponder_uuid="t-1",
    )


def cfg(
    norad_id: int, priority: int = 0, min_el: float = 10.0, enabled: bool = True
) -> SatelliteConfig:
    return SatelliteConfig(
        norad_id=norad_id, priority=priority, min_elevation_deg=min_el, enabled=enabled
    )


def run(  # noqa: PLR0913 - one keyword per resolve input keeps tests short
    passes: list[Pass],
    configs: list[SatelliteConfig] | None = None,
    *,
    forced: set[PassKey] | None = None,
    auto: bool = True,
    lead: timedelta = timedelta(0),
    running: PassKey | None = None,
    finished: set[PassKey] | None = None,
) -> dict[str, ScheduledPass]:
    configs = configs if configs is not None else [cfg(p.norad_id) for p in passes]
    result = resolve(
        ResolveInput(
            passes=passes,
            configs={c.norad_id: c for c in configs},
            forced=forced or set(),
            auto=auto,
            lead=lead,
            running=running,
            finished=finished or set(),
        )
    )
    return {r.name: r for r in result}


def test_auto_off_leaves_everything_candidate() -> None:
    got = run([make_pass(1, "A", T0, 10, 50)], auto=False)
    assert (got["A"].status, got["A"].reason) == (S.CANDIDATE, "auto off")


def test_queues_passes_above_the_satellite_minimum() -> None:
    low = make_pass(1, "Low", T0, 10, 9.9)
    ok = make_pass(2, "Ok", T0 + timedelta(hours=1), 10, 10.0)
    got = run([low, ok])
    assert (got["Low"].status, got["Low"].reason) == (S.CANDIDATE, "below 10° minimum")
    assert (got["Ok"].status, got["Ok"].reason) == (S.QUEUED, None)


def test_untrackable_pass_is_candidate_even_when_forced() -> None:
    p = make_pass(1, "A", T0, 10, 50, trackable=False)
    got = run([p], forced={pass_key(p)})
    assert (got["A"].status, got["A"].reason) == (S.CANDIDATE, "not trackable")


def test_forced_pass_ignores_auto_off_and_minimum() -> None:
    p = make_pass(1, "A", T0, 10, 3.0)
    got = run([p], forced={pass_key(p)}, auto=False)
    assert got["A"].status == S.FORCED


def test_overlap_forced_beats_priority() -> None:
    a = make_pass(1, "A", T0, 10, 20)
    b = make_pass(2, "B", T0 + timedelta(minutes=5), 10, 80)
    got = run([a, b], [cfg(1), cfg(2, priority=5)], forced={pass_key(a)})
    assert got["A"].status == S.FORCED
    assert (got["B"].status, got["B"].reason) == (S.SKIPPED, "overlaps A (forced)")


def test_overlap_forced_later_pass_beats_earlier_queued() -> None:
    a = make_pass(1, "A", T0, 10, 80)
    b = make_pass(2, "B", T0 + timedelta(minutes=5), 10, 20)
    got = run([a, b], forced={pass_key(b)})
    assert got["B"].status == S.FORCED
    assert (got["A"].status, got["A"].reason) == (S.SKIPPED, "overlaps B (forced)")


def test_overlap_two_forced_earlier_aos_wins() -> None:
    a = make_pass(1, "A", T0, 10, 20)
    b = make_pass(2, "B", T0 + timedelta(minutes=5), 10, 80)
    got = run([a, b], forced={pass_key(a), pass_key(b)})
    assert got["A"].status == S.FORCED
    assert (got["B"].status, got["B"].reason) == (S.SKIPPED, "overlaps A (forced, earlier)")


def test_overlap_priority_beats_elevation() -> None:
    a = make_pass(1, "A", T0, 10, 20)
    b = make_pass(2, "B", T0 + timedelta(minutes=5), 10, 80)
    got = run([a, b], [cfg(1, priority=2), cfg(2)])
    assert got["A"].status == S.QUEUED
    assert (got["B"].status, got["B"].reason) == (S.SKIPPED, "overlaps A (priority 2 > 0)")


def test_overlap_tie_goes_to_higher_max_elevation() -> None:
    a = make_pass(1, "A", T0, 10, 62.1)
    b = make_pass(2, "B", T0 + timedelta(minutes=5), 10, 40.0)
    got = run([a, b])
    assert (got["B"].status, got["B"].reason) == (
        S.SKIPPED,
        "overlaps A (max elevation 62.1° > 40.0°)",
    )


def test_overlap_later_pass_with_higher_elevation_displaces_earlier() -> None:
    a = make_pass(1, "A", T0, 10, 40.0)
    b = make_pass(2, "B", T0 + timedelta(minutes=5), 10, 62.1)
    got = run([a, b])
    assert got["B"].status == S.QUEUED
    assert (got["A"].status, got["A"].reason) == (
        S.SKIPPED,
        "overlaps B (max elevation 62.1° > 40.0°)",
    )


def test_overlap_full_tie_goes_to_earlier_aos() -> None:
    a = make_pass(1, "A", T0, 10, 50)
    b = make_pass(2, "B", T0 + timedelta(minutes=5), 10, 50)
    got = run([b, a])
    assert got["A"].status == S.QUEUED
    assert (got["B"].status, got["B"].reason) == (S.SKIPPED, "overlaps A (earlier)")


def test_lead_time_counts_as_overlap() -> None:
    a = make_pass(1, "A", T0, 10, 50)
    b = make_pass(2, "B", T0 + timedelta(minutes=12), 10, 40)
    assert run([a, b])["B"].status == S.QUEUED
    got = run([a, b], lead=timedelta(minutes=5))
    assert (got["B"].status, got["B"].reason) == (
        S.SKIPPED,
        "overlaps A (max elevation 50.0° > 40.0°)",
    )


def test_same_satellite_consecutive_passes_both_queue() -> None:
    a = make_pass(1, "A", T0, 10, 50)
    b = make_pass(1, "A2", T0 + timedelta(minutes=90), 10, 50)
    got = run([a, b], lead=timedelta(minutes=2))
    assert (got["A"].status, got["A2"].status) == (S.QUEUED, S.QUEUED)


def test_loser_does_not_defeat_a_later_pass() -> None:
    a = make_pass(1, "A", T0, 10, 80)
    b = make_pass(2, "B", T0 + timedelta(minutes=8), 10, 30)
    c = make_pass(3, "C", T0 + timedelta(minutes=12), 10, 20)
    got = run([a, b, c])
    assert (got["A"].status, got["B"].status, got["C"].status) == (S.QUEUED, S.SKIPPED, S.QUEUED)


def test_running_pass_blocks_queued_overlaps_but_not_forced() -> None:
    r = make_pass(1, "R", T0, 10, 20)
    q = make_pass(2, "Q", T0 + timedelta(minutes=2), 10, 80)
    f = make_pass(3, "F", T0 + timedelta(minutes=3), 10, 10)
    got = run([r, q, f], forced={pass_key(f)}, running=pass_key(r))
    assert got["R"].status == S.RUNNING
    assert (got["Q"].status, got["Q"].reason) == (S.SKIPPED, "overlaps R (running)")
    assert got["F"].status == S.FORCED


def test_running_forced_pass_blocks_a_later_forced_overlap() -> None:
    r = make_pass(1, "R", T0, 10, 20)
    f = make_pass(2, "F", T0 + timedelta(minutes=5), 10, 80)
    got = run([r, f], forced={pass_key(r), pass_key(f)}, running=pass_key(r))
    assert got["R"].status == S.RUNNING
    assert (got["F"].status, got["F"].reason) == (S.SKIPPED, "overlaps R (forced, earlier)")


def test_running_forced_pass_leaves_a_forced_pass_clear_of_it_forced() -> None:
    r = make_pass(1, "R", T0, 10, 20)
    f = make_pass(2, "F", T0 + timedelta(hours=1), 10, 80)
    got = run(
        [r, f], forced={pass_key(r), pass_key(f)}, running=pass_key(r), lead=timedelta(seconds=120)
    )
    assert got["F"].status == S.FORCED


def test_finished_passes_are_done() -> None:
    a = make_pass(1, "A", T0, 10, 50)
    b = make_pass(2, "B", T0 + timedelta(minutes=5), 10, 40)
    got = run([a, b], finished={pass_key(a)})
    assert (got["A"].status, got["A"].reason) == (S.DONE, None)
    assert got["B"].status == S.QUEUED


def test_missing_config_is_candidate_not_enabled() -> None:
    got = run([make_pass(1, "A", T0, 10, 50)], configs=[])
    assert (got["A"].status, got["A"].reason) == (S.CANDIDATE, "not enabled")


def test_disabled_config_is_candidate_not_enabled() -> None:
    got = run([make_pass(1, "A", T0, 10, 50)], [cfg(1, enabled=False)])
    assert (got["A"].status, got["A"].reason) == (S.CANDIDATE, "not enabled")


def test_result_carries_priority_and_minimum_from_config() -> None:
    got = run([make_pass(1, "A", T0, 10, 50)], [cfg(1, priority=3, min_el=15.0)])
    assert (got["A"].priority, got["A"].min_elevation_deg) == (3, 15.0)


def test_result_sorted_by_aos_then_norad() -> None:
    passes = [
        make_pass(9, "Late", T0 + timedelta(hours=2), 5, 50),
        make_pass(7, "Same7", T0, 5, 50),
        make_pass(3, "Same3", T0, 5, 50),
    ]
    result = resolve(
        ResolveInput(
            passes=passes,
            configs={},
            forced=set(),
            auto=True,
            lead=timedelta(0),
            running=None,
            finished=set(),
        )
    )
    assert [r.name for r in result] == ["Same3", "Same7", "Late"]


def _never_demoted_passes() -> list[Pass]:
    return [
        make_pass(1, "A", T0, 20, 50),
        make_pass(2, "B", T0 + timedelta(minutes=2), 6, 30),
        make_pass(3, "C", T0 + timedelta(minutes=18), 12, 20),
    ]


def test_winner_is_never_demoted() -> None:
    a, b, c = _never_demoted_passes()
    got = run([a, b, c], forced={pass_key(c)})
    assert (got["A"].status, got["A"].reason) == (S.SKIPPED, "overlaps C (forced)")
    assert (got["B"].status, got["C"].status) == (S.QUEUED, S.FORCED)


def test_forced_pass_without_config_is_forced() -> None:
    p = make_pass(1, "A", T0, 10, 3.0)
    got = run([p], configs=[], forced={pass_key(p)}, auto=False)
    assert (got["A"].status, got["A"].reason) == (S.FORCED, None)


def test_unforced_pass_without_config_is_not_enabled_even_with_auto_off() -> None:
    got = run([make_pass(1, "A", T0, 10, 50)], configs=[], auto=False)
    assert (got["A"].status, got["A"].reason) == (S.CANDIDATE, "not enabled")


def test_strongest_pass_with_latest_aos_still_wins_over_the_middle_one() -> None:
    early = make_pass(1, "Early", T0, 10, 40)
    middle = make_pass(2, "Middle", T0 + timedelta(minutes=8), 12, 50)
    strong = make_pass(3, "Strong", T0 + timedelta(minutes=18), 10, 80)
    got = run([early, middle, strong])
    assert (got["Middle"].status, got["Middle"].reason) == (
        S.SKIPPED,
        "overlaps Strong (max elevation 80.0° > 50.0°)",
    )
    assert (got["Early"].status, got["Strong"].status) == (S.QUEUED, S.QUEUED)


def test_loser_overlapping_two_winners_names_the_strongest() -> None:
    first = make_pass(1, "First", T0, 10, 60)
    strongest = make_pass(2, "Strongest", T0 + timedelta(minutes=20), 10, 70)
    loser = make_pass(3, "Loser", T0 + timedelta(minutes=8), 14, 30)
    got = run([first, loser, strongest])
    assert (got["Loser"].status, got["Loser"].reason) == (
        S.SKIPPED,
        "overlaps Strongest (max elevation 70.0° > 30.0°)",
    )
    assert (got["First"].status, got["Strongest"].status) == (S.QUEUED, S.QUEUED)


def test_full_tie_goes_to_lower_norad_id_whatever_the_input_order() -> None:
    low = make_pass(5, "Low", T0, 10, 50)
    high = make_pass(9, "High", T0, 10, 50)
    for passes in ([low, high], [high, low]):
        got = run(passes)
        assert got["Low"].status == S.QUEUED
        assert (got["High"].status, got["High"].reason) == (
            S.SKIPPED,
            "overlaps Low (lower catalog number)",
        )
