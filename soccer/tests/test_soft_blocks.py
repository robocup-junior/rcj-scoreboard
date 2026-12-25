"""The `soft` event-block kind: avoided by auto-place, usable with a warning, confirmed by hand (#411)."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
from django.utils import timezone

from core.models import tournament_tz
from core.tests.factories import make_event_block
from soccer.models import Match
from soccer.schedule import problems
from soccer.schedule.autoplace import autoplace_stage, predict_autoplace
from soccer.schedule.changes import ScheduleChange, ScheduleChangeError
from soccer.schedule.report import UnplacedReason
from soccer.tests.calendar_moves_helpers import run_variants
from soccer.tests.schedule_changes_helpers import change_schedule
from soccer.tests.scheduling_helpers import (
    at,
    open_field,
    pending_match,
    scheduled_match,
    with_referees,
)

pytestmark = pytest.mark.django_db

T = datetime.time


@pytest.fixture(autouse=True)
def no_rest(tournament):
    template = tournament.schedule_template
    template.rest_free_slots = 0
    template.save()


def soft(tournament, start, end, **kwargs):
    defaults = {"name": "Lunch meeting", "kind": "soft", "grid_after": ""}
    defaults.update(date=tournament.start_date, starts_at=start, ends_at=end)
    return make_event_block(tournament=tournament, **{**defaults, **kwargs})


def hard(tournament, start, end, **kwargs):
    return soft(
        tournament, start, end, name="Ceremony", kind="blocked", grid_after="restart", **kwargs
    )


def starts(*matches):
    return [Match.objects.get(pk=m.pk).scheduled_start for m in matches]


def place(stage, n):
    matches = [pending_match(stage, duration=None) for _ in range(n)]
    report = autoplace_stage(with_referees(stage, 0))
    return matches, report


def overlaps(start, block_start, block_end, minutes=40):
    return start < block_end and block_start < start + datetime.timedelta(minutes=minutes)


# --- the model ----------------------------------------------------------------------------


def _soft_is_a_valid_kind_with_no_grid_restart_and_not_one_per_day(tournament):
    soft(tournament, T(12), T(13))
    soft(tournament, T(12), T(13), name="Another")  # not the one-lunch-a-day rule
    event = soft(tournament, T(14), T(15), grid_after="restart")
    with pytest.raises(ValidationError):  # a grid restart belongs to the Avoid label
        event.full_clean()


# --- auto-place ---------------------------------------------------------------------------


def _auto_place_avoids_a_soft_block_when_it_can(tournament, league, stage):
    open_field(tournament, end=T(13))
    soft(tournament, T(10), T(10, 45))
    matches, report = place(stage, 4)
    for start in starts(*matches):
        assert start is not None and not overlaps(start, at(tournament, 10), at(tournament, 10, 45))
    assert all(not placement.warnings for placement in report.placed)
    assert report.unplaced == []


def _a_soft_block_does_not_restart_the_grid(tournament, league, stage):
    open_field(tournament, end=T(13))
    soft(tournament, T(10), T(10, 45))
    matches, _ = place(stage, 4)
    minutes = [(s.hour * 60 + s.minute - 9 * 60) % 40 for s in starts(*matches)]
    assert minutes == [0, 0, 0, 0]  # still on the 09:00 + 40k grid


def _auto_place_uses_a_soft_block_with_a_warning_when_nothing_else_fits(tournament, league, stage):
    open_field(tournament, end=T(10, 30))  # room for 09:00 and one more
    soft(tournament, T(9, 40), T(10, 30))
    matches, report = place(stage, 2)
    assert all(start is not None for start in starts(*matches))
    warned = [p for p in report.placed if p.warnings]
    assert len(warned) == 1
    assert warned[0].warnings == ("scheduled in a Try to avoid calendar item: Lunch meeting",)
    assert report.unplaced == []
    assert report.placed_count == 2


def _first_pass_places_everything_it_can_outside_soft_blocks(tournament, league, stage):
    """Pass 2 only takes what pass 1 could not: no match is warned needlessly."""
    open_field(tournament, end=T(10, 30))
    soft(tournament, T(9, 40), T(10, 30))
    _, report = place(stage, 2)
    first = min(report.placed, key=lambda p: p.start)
    assert first.warnings == ()


def _auto_place_never_uses_a_blocked_period_even_in_the_second_pass(tournament, league, stage):
    open_field(tournament, end=T(10, 30))
    hard(tournament, T(9, 40), T(10, 30))
    soft(tournament, T(9, 40), T(10, 30))
    matches, report = place(stage, 2)
    assert starts(matches[1]) == [None]
    assert [u.reason for u in report.unplaced] == [UnplacedReason.NO_VALID_SLOT]


def _a_soft_block_of_another_league_is_ignored(tournament, league, stage):
    from core.tests.factories import LeagueFactory

    open_field(tournament, end=T(10, 30))
    soft(tournament, T(9, 40), T(10, 30), league=LeagueFactory(tournament=tournament))
    _, report = place(stage, 2)
    assert all(not p.warnings for p in report.placed)


def _a_dry_run_reports_the_same_warning(tournament, league, stage):
    open_field(tournament, end=T(10, 30))
    soft(tournament, T(9, 40), T(10, 30))
    for _ in range(2):
        pending_match(stage, duration=None)
    report = predict_autoplace(with_referees(stage, 0))
    assert any(p.warnings for p in report.placed)


def _the_report_panel_lists_matches_in_a_soft_block(tournament, league, stage):
    from django.template.loader import render_to_string

    from soccer.importance import ImportanceContext
    from soccer.views.autoplace import _AutoplaceReport, _proposed_row

    open_field(tournament, end=T(10, 30))
    soft(tournament, T(9, 40), T(10, 30))
    for _ in range(2):
        pending_match(stage, duration=None)
    result = predict_autoplace(with_referees(stage, 0))
    report = _AutoplaceReport(
        placed=[
            _proposed_row(p, tournament_tz(tournament), ImportanceContext())._asdict()
            for p in result.placed
        ],
    )
    html = render_to_string("stage/autoplace_report.html", {"report": report, "caps": []})
    assert "Scheduled in a Try to avoid time" in html
    assert "scheduled in a Try to avoid calendar item: Lunch meeting" in html


# --- by hand ------------------------------------------------------------------------------


def _move(match, field, hour, minute=0):
    return ScheduleChange(
        match, match.version, at(match.stage.league.tournament, hour, minute), field
    )


def _manual_move_into_a_soft_block_warns_then_confirms_and_logs(stage, host):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field, start=at(tournament, 12))
    soft(tournament, T(9), T(9, 45))

    with pytest.raises(ScheduleChangeError) as error:
        change_schedule([_move(match, field, 9, 30)])
    assert error.value.needs_confirm
    assert (
        "Try to avoid calendar item" in error.value.errors[0]
        and f"Lunch meeting (09:00-{at(tournament, 9, 45):%H:%M %Z})" in error.value.errors[0]
    )
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 12)

    change_schedule([_move(match, field, 9, 30)], actor=host, confirmed_kinds={problems.SOFT_BLOCK})
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 30)
    entry = LogEntry.objects.filter(object_pk=str(match.pk), actor=host).latest("pk")
    assert (
        entry.changes_dict["confirmed_soft_block"][1]
        == f"Lunch meeting (09:00-{at(tournament, 9, 45):%H:%M %Z})"
    )


def _a_real_clash_is_not_waved_through_by_the_soft_confirmation(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field, start=at(tournament, 12))
    scheduled_match(stage, field=field, start=at(tournament, 9, 30))
    soft(tournament, T(9), T(9, 45))
    with pytest.raises(ScheduleChangeError) as error:
        change_schedule([_move(match, field, 9, 30)], confirmed_kinds={problems.SOFT_BLOCK})
    assert not error.value.needs_confirm


# --- the problem scan ---------------------------------------------------------------------


def _problem_scan_calls_soft_a_warning_and_blocked_an_error(tournament, stage):
    field = open_field(tournament)
    inside_soft = scheduled_match(stage, field=field, start=at(tournament, 9, 10))
    inside_hard = scheduled_match(stage, field=open_field(tournament), start=at(tournament, 11, 10))
    soft(tournament, T(9), T(9, 45))
    hard(tournament, T(11), T(11, 45))
    found = {p.match.pk: p for p in problems.detect(tournament)}
    assert found[inside_soft.pk].kind == problems.SOFT_BLOCK
    assert found[inside_soft.pk].severity == "warning"
    assert found[inside_hard.pk].kind == problems.BLOCKED_PERIOD
    assert found[inside_hard.pk].severity == "error"


def _v3_11_the_problem_scan_ignores_an_info_only_soft_block(tournament, stage):
    scheduled_match(stage, field=open_field(tournament), start=at(tournament, 9, 10))
    block = soft(tournament, T(9), T(9, 45))
    assert [p.kind for p in problems.detect(tournament)] == [problems.SOFT_BLOCK]
    block.scheduling = "info"
    block.save(update_fields=["scheduling"])
    assert problems.detect(tournament) == []


# --- the lunch cascade stays out of it ----------------------------------------------------


def _a_soft_block_is_not_a_lunch_window(tournament, league, stage):
    from soccer.schedule.occupancy import _build_preload

    soft(tournament, T(12), T(13), name="Lunch")
    state = _build_preload(stage)
    assert state.lunches == [] and len(state.soft_blocks) == 1 and state.blocks == []


def _a_soft_confirmation_does_not_cover_a_blocked_period_it_never_showed(stage, host):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field, start=at(tournament, 12))
    soft(tournament, T(9), T(9, 45))
    hard(tournament, T(10), T(10, 30))

    with pytest.raises(ScheduleChangeError) as asked:
        change_schedule([_move(match, field, 9, 30)])
    assert asked.value.confirm_kinds == {problems.SOFT_BLOCK}

    with pytest.raises(ScheduleChangeError) as again:
        change_schedule([_move(match, field, 10, 10)], confirmed_kinds={problems.SOFT_BLOCK})
    assert again.value.needs_confirm
    assert again.value.confirm_kinds == {problems.SOFT_BLOCK, problems.BLOCKED_PERIOD}
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 12)


# --- V3-5: multi-day and overnight blocks ---------------------------------------------------


def _long_block(tournament, start, end, kind="blocked", **kwargs):
    import zoneinfo

    from core.models import TeamEvent

    tz = zoneinfo.ZoneInfo(tournament.timezone)
    day = tournament.start_date
    return TeamEvent.objects.create(
        tournament=tournament,
        name="Closure",
        kind=kind,
        starts_at=datetime.datetime.combine(day + datetime.timedelta(days=start[0]), start[1], tz),
        ends_at=datetime.datetime.combine(day + datetime.timedelta(days=end[0]), end[1], tz),
        grid_after="restart" if kind == "blocked" else "",
        published_at=timezone.now() if kind == "blocked" else None,
        public=kind == "blocked",
        **kwargs,
    )


def _v3_5_auto_place_keeps_out_of_an_overnight_block_that_ends_on_the_day(
    tournament, league, stage
):
    open_field(tournament, end=T(13))
    _long_block(tournament, (-1, T(22)), (0, T(10)))  # 22:00 the evening before until 10:00
    matches, report = place(stage, 2)
    for start in starts(*matches):
        assert start is not None and start >= at(tournament, 10)
    assert report.unplaced == []


def _v3_5_a_block_covers_every_day_it_spans_and_soft_ones_too(tournament, league, stage):
    from soccer.schedule.occupancy import _build_preload, _day_blocks, _day_soft_blocks

    _long_block(tournament, (-1, T(22)), (1, T(8)))
    _long_block(tournament, (0, T(20)), (2, T(0)), kind="soft")  # ends at midnight: not day 3
    state = _build_preload(stage)
    day = tournament.start_date
    one = datetime.timedelta(days=1)
    assert [len(_day_blocks(league, day + n * one, state)) for n in (-2, -1, 0, 1, 2)] == [
        0,
        1,
        1,
        1,
        0,
    ]
    assert [len(_day_soft_blocks(league, day + n * one, state)) for n in (-1, 0, 1, 2)] == [
        0,
        1,
        1,
        0,
    ]


# --- the labels (CONCEPT3-1 a): Avoid and Try to avoid on any event --------------------------


def _a_lunch_labelled_avoid_behaves_like_a_blocked_period(tournament, league, stage):
    open_field(tournament, end=T(10, 30))
    make_event_block(
        tournament=tournament,
        name="Lunch",
        kind="lunch",
        scheduling="avoid",
        grid_after="restart",
        date=tournament.start_date,
        starts_at=T(9, 40),
        ends_at=T(10, 30),
    )
    matches, report = place(stage, 2)
    assert starts(matches[1]) == [None]
    assert [u.reason for u in report.unplaced] == [UnplacedReason.NO_VALID_SLOT]


def _a_lunch_labelled_try_to_avoid_is_used_only_with_a_warning(tournament, league, stage):
    open_field(tournament, end=T(10, 30))
    make_event_block(
        tournament=tournament,
        name="Lunch",
        kind="lunch",
        scheduling="try",
        date=tournament.start_date,
        starts_at=T(9, 40),
        ends_at=T(10, 30),
    )
    matches, report = place(stage, 2)
    assert all(start is not None for start in starts(*matches))
    assert len([p for p in report.placed if p.warnings]) == 1


def _the_problem_scan_reads_labels_not_the_category(tournament, stage):
    match = scheduled_match(stage, field=open_field(tournament), start=at(tournament, 9, 10))
    block = hard(tournament, T(9), T(9, 45))
    assert [p.kind for p in problems.detect(tournament)] == [problems.BLOCKED_PERIOD]
    block.scheduling = ""  # untick Avoid: the category stays, nothing blocks any more
    block.grid_after = ""
    block.save()
    assert problems.detect(tournament) == []
    block.scheduling = "try"
    block.save()
    assert [(p.kind, p.match.pk) for p in problems.detect(tournament)] == [
        (problems.SOFT_BLOCK, match.pk)
    ]


def test_soft_blocks(tournament, league, stage, host):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            _soft_is_a_valid_kind_with_no_grid_restart_and_not_one_per_day,
            _auto_place_avoids_a_soft_block_when_it_can,
            _a_soft_block_does_not_restart_the_grid,
            _auto_place_uses_a_soft_block_with_a_warning_when_nothing_else_fits,
            _first_pass_places_everything_it_can_outside_soft_blocks,
            _auto_place_never_uses_a_blocked_period_even_in_the_second_pass,
            _a_soft_block_of_another_league_is_ignored,
            _a_dry_run_reports_the_same_warning,
            _the_report_panel_lists_matches_in_a_soft_block,
            _manual_move_into_a_soft_block_warns_then_confirms_and_logs,
            _a_real_clash_is_not_waved_through_by_the_soft_confirmation,
            _problem_scan_calls_soft_a_warning_and_blocked_an_error,
            _v3_11_the_problem_scan_ignores_an_info_only_soft_block,
            _a_soft_block_is_not_a_lunch_window,
            _a_soft_confirmation_does_not_cover_a_blocked_period_it_never_showed,
            _v3_5_auto_place_keeps_out_of_an_overnight_block_that_ends_on_the_day,
            _v3_5_a_block_covers_every_day_it_spans_and_soft_ones_too,
            _a_lunch_labelled_avoid_behaves_like_a_blocked_period,
            _a_lunch_labelled_try_to_avoid_is_used_only_with_a_warning,
            _the_problem_scan_reads_labels_not_the_category,
        ],
        tournament=tournament,
        league=league,
        stage=stage,
        host=host,
    )
