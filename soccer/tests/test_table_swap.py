"""R12: move the remaining matches of a broken table to another one, keeping their times."""

import datetime

import pytest
from auditlog.models import LogEntry

from core.calendar.hours import effective_windows
from core.tests.factories import FieldFactory, LeagueFactory, make_event_block
from soccer.models import FieldAvailability, Match
from soccer.schedule.table_swap import (
    MOVED,
    NEEDS_CONFIRM,
    REFUSED,
    TableSwapError,
    remaining_matches,
    run_swap,
)
from soccer.tests.scheduling_helpers import at, open_field, scheduled_match, slot_25

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _setup(tournament):
    slot_25(tournament)
    template = tournament.schedule_template
    template.rest_free_slots = 0
    template.save()


@pytest.fixture
def tables(tournament):
    broken = open_field(tournament, name="Table 1", short_name="T1")
    spare = open_field(tournament, name="Table 3", short_name="T3")
    return broken, spare


def _on(stage, field, hour, minute=0, **kwargs):
    return scheduled_match(
        stage, start=at(stage.league.tournament, hour, minute), field=field, **kwargs
    )


def _swap(tournament, source, target, hour=10, **kwargs):
    return run_swap(tournament, source, target, at(tournament, hour), **kwargs)


def test_only_unplayed_matches_from_the_time_on_move_and_times_stay(tournament, stage, tables):
    broken, spare = tables
    before = _on(stage, broken, 9)
    first = _on(stage, broken, 10)
    second = _on(stage, broken, 10, 25)
    played = _on(stage, broken, 11, status=Match.Status.CANCELLED)
    elsewhere = _on(stage, spare, 11)
    plan = _swap(tournament, broken, spare, apply=True)
    assert [r.match.pk for r in plan.moved] == [first.pk, second.pk]
    for match, field, start in (
        (before, broken, at(tournament, 9)),
        (first, spare, at(tournament, 10)),
        (second, spare, at(tournament, 10, 25)),
        (played, broken, at(tournament, 11)),
        (elsewhere, spare, at(tournament, 11)),
    ):
        match.refresh_from_db()
        assert (match.field, match.scheduled_start) == (field, start)
    assert plan.applied


def test_preview_changes_nothing_but_judges_as_applying_would(tournament, stage, tables):
    broken, spare = tables
    match = _on(stage, broken, 10)
    plan = _swap(tournament, broken, spare, apply=False)
    assert [r.status for r in plan.rows] == [MOVED]
    match.refresh_from_db()
    assert match.field == broken
    assert not plan.applied
    # Availability is rolled back too.
    assert FieldAvailability.objects.filter(field=broken).count() == 1


def _windows(field_obj, day):
    return sorted(
        (w.starts_at, w.ends_at)
        for w in FieldAvailability.objects.filter(field=field_obj, date=day)
    )


def test_a_hard_conflict_on_the_new_table_moves_nothing(tournament, stage, tables):
    # SSC-073: the swap is all or nothing, so no match is left behind on the dropped table.
    broken, spare = tables
    clash = _on(stage, broken, 10)
    fine = _on(stage, broken, 10, 50)
    blocker = _on(stage, spare, 10)  # the spare is busy at 10:00
    plan = _swap(tournament, broken, spare, apply=True)
    by_pk = {r.match.pk: r for r in plan.rows}
    assert by_pk[clash.pk].status == REFUSED
    assert by_pk[fine.pk].status == MOVED
    assert not plan.applied
    clash.refresh_from_db(), fine.refresh_from_db(), blocker.refresh_from_db()
    assert clash.field == broken and fine.field == broken and blocker.field == spare
    # The hours stay as they were too, and no swap is logged.
    day = tournament.start_date
    assert _windows(broken, day) == [(datetime.time(9), datetime.time(12))]
    entries = LogEntry.objects.filter(content_type__model="field", object_pk=str(broken.pk))
    assert not any("table_swap" in entry.changes for entry in entries)


def test_an_unaccepted_warning_keeps_every_match_on_the_old_table(tournament, stage, tables):
    broken, spare = tables
    warned = _on(stage, broken, 10)
    fine = _on(stage, broken, 11)
    make_event_block(
        tournament=tournament,
        name="Avoid",
        date=tournament.start_date,
        starts_at=datetime.time(10),
        ends_at=datetime.time(10, 25),
        kind="soft",
    )
    plan = _swap(tournament, broken, spare, apply=True)
    assert [r.status for r in plan.rows] == [NEEDS_CONFIRM, MOVED]
    assert not plan.applied
    fine.refresh_from_db()
    assert fine.field == broken
    plan = _swap(tournament, broken, spare, apply=True, confirm_pks=[warned.pk])
    assert plan.applied
    assert {m.field for m in Match.objects.filter(pk__in=[warned.pk, fine.pk])} == {spare}


def test_a_swap_exchanges_the_hours_from_the_time_on_and_the_tables_settings(
    tournament, stage, league
):
    broken = open_field(
        tournament, name="Table 1", short_name="T1", table_type="2v2", feature_table=True
    )
    broken.leagues.set([league])
    spare = open_field(
        tournament,
        name="Table 3",
        short_name="T3",
        start=datetime.time(8),
        end=datetime.time(10, 30),
        is_test=True,
    )
    earlier = _on(stage, broken, 9)
    match = _on(stage, broken, 10)
    # Without the swap the spare is a test field: the move asks first.
    assert _swap(tournament, broken, spare, mode="none").rows[0].status == NEEDS_CONFIRM
    plan = _swap(tournament, broken, spare, mode="swap", apply=True)
    assert plan.applied and plan.availability
    match.refresh_from_db(), earlier.refresh_from_db()
    assert match.field == spare and earlier.field == broken
    day = tournament.start_date
    # Before 10:00 each keeps its own hours; from then on each has the other's.
    assert _windows(broken, day) == [(datetime.time(9), datetime.time(10, 30))]
    assert _windows(spare, day) == [(datetime.time(8), datetime.time(12))]
    broken.refresh_from_db(), spare.refresh_from_db()
    assert (spare.table_type, spare.feature_table, spare.is_test) == ("2v2", True, False)
    assert (broken.feature_table, broken.is_test) == (False, True)
    assert list(spare.leagues.all()) == [league] and not broken.leagues.exists()
    updates = LogEntry.objects.filter(
        content_type__model="field", object_pk=str(spare.pk), action=LogEntry.Action.UPDATE
    )
    assert any("is_test" in entry.changes for entry in updates)


def test_a_swap_leaves_earlier_days_as_they_were(tournament, stage, league):
    league.day_starts_at, league.day_ends_at = datetime.time(9), datetime.time(12)
    league.save()
    other = LeagueFactory(
        tournament=tournament, day_starts_at=datetime.time(13), day_ends_at=datetime.time(17)
    )
    broken, spare = FieldFactory(tournament=tournament), FieldFactory(tournament=tournament)
    broken.leagues.set([league])
    spare.leagues.set([other])
    day1 = tournament.start_date
    day2, day3 = day1 + datetime.timedelta(days=1), day1 + datetime.timedelta(days=2)
    since = at(tournament, 10) + datetime.timedelta(days=1)
    match = scheduled_match(stage, start=since, field=broken)
    before = {f.pk: effective_windows(f, day1) for f in (broken, spare)}
    plan = run_swap(tournament, broken, spare, since, mode="swap", apply=True)
    assert plan.applied
    match.refresh_from_db()
    assert match.field == spare
    # The leagues swapped, yet the day before keeps the hours it had.
    assert {f.pk: effective_windows(f, day1) for f in (broken, spare)} == before
    assert effective_windows(broken, day2) == [
        (datetime.time(9), datetime.time(10)),
        (datetime.time(13), datetime.time(17)),
    ]
    assert effective_windows(spare, day2) == [(datetime.time(10), datetime.time(12))]
    assert effective_windows(broken, day3) == [(datetime.time(13), datetime.time(17))]
    assert effective_windows(spare, day3) == [(datetime.time(9), datetime.time(12))]


def test_a_closed_new_table_asks_unless_the_playing_times_come_along(tournament, stage):
    # Q3 (2026-11-05): a table outside its playing times is a red confirmation, not a refusal.
    broken = open_field(tournament, name="Table 1", short_name="T1")
    closed = open_field(
        tournament, name="Table 3", short_name="T3", start=datetime.time(14), end=datetime.time(15)
    )
    match = _on(stage, broken, 10)
    plan = _swap(tournament, broken, closed, mode="none", apply=False)
    assert plan.rows[0].status == NEEDS_CONFIRM
    plan = _swap(tournament, broken, closed, mode="move", apply=True)
    assert plan.rows[0].status == MOVED
    match.refresh_from_db()
    assert match.field == closed


def test_move_takes_the_playing_times_from_the_cut_over_and_copy_keeps_them(tournament, stage):
    broken = open_field(
        tournament, name="Table 1", short_name="T1", start=datetime.time(9), end=datetime.time(12)
    )
    spare = open_field(
        tournament, name="Table 3", short_name="T3", start=datetime.time(13), end=datetime.time(14)
    )
    _on(stage, broken, 10)
    plan = _swap(tournament, broken, spare, mode="move", apply=True)
    assert plan.availability
    day = tournament.start_date
    windows = lambda f: sorted(  # noqa: E731
        (w.starts_at, w.ends_at) for w in FieldAvailability.objects.filter(field=f, date=day)
    )
    assert windows(broken) == [(datetime.time(9), datetime.time(10))]
    assert windows(spare) == [
        (datetime.time(10), datetime.time(12)),
        (datetime.time(13), datetime.time(14)),
    ]

    other_broken = open_field(tournament, name="Table 5", short_name="T5")
    other_spare = open_field(
        tournament, name="Table 7", short_name="T7", start=datetime.time(13), end=datetime.time(14)
    )
    _on(stage, other_broken, 10)
    _swap(tournament, other_broken, other_spare, mode="copy", apply=True)
    assert windows(other_broken) == [(datetime.time(9), datetime.time(12))]
    assert (datetime.time(10), datetime.time(12)) in windows(other_spare)


def test_move_also_closes_later_days_of_the_broken_table(tournament, stage):
    broken = open_field(tournament, name="Table 1", short_name="T1")
    spare = open_field(tournament, name="Table 3", short_name="T3")
    next_day = tournament.start_date + datetime.timedelta(days=1)
    FieldAvailability.objects.create(
        field=broken, date=next_day, starts_at=datetime.time(9), ends_at=datetime.time(12)
    )
    _swap(tournament, broken, spare, mode="move", apply=True)
    assert not FieldAvailability.objects.filter(field=broken, date=next_day).exists()
    assert FieldAvailability.objects.filter(field=spare, date=next_day).exists()


def test_a_soft_warning_needs_the_hosts_confirmation_per_match(tournament, stage, tables):
    broken, spare = tables
    warned = _on(stage, broken, 10)
    make_event_block(
        tournament=tournament,
        name="Avoid",
        date=tournament.start_date,
        starts_at=datetime.time(10),
        ends_at=datetime.time(10, 25),
        kind="soft",
    )
    plan = _swap(tournament, broken, spare, apply=True)
    assert plan.rows[0].status == NEEDS_CONFIRM
    warned.refresh_from_db()
    assert warned.field == broken
    plan = _swap(tournament, broken, spare, apply=True, confirm_pks=[warned.pk])
    assert plan.rows[0].status == MOVED
    warned.refresh_from_db()
    assert warned.field == spare
    entry = LogEntry.objects.filter(content_type__model="match", object_pk=str(warned.pk)).latest(
        "timestamp"
    )
    assert "confirmed_soft_block" in entry.changes


def test_every_move_and_the_swap_itself_are_audit_logged(tournament, stage, tables, host):
    broken, spare = tables
    match = _on(stage, broken, 10)
    _swap(tournament, broken, spare, apply=True, actor=host)
    entries = LogEntry.objects.filter(
        content_type__model="match", object_pk=str(match.pk)
    ).order_by("timestamp")
    assert entries.last().actor == host
    summary = LogEntry.objects.filter(content_type__model="field", object_pk=str(broken.pk)).latest(
        "timestamp"
    )
    assert "table_swap" in summary.changes
    assert "Table 3" in str(summary.changes["table_swap"])
    assert FieldAvailability.objects.filter(field=spare).count() == 1
    assert LogEntry.objects.filter(content_type__model="fieldavailability", actor=host).exists()


def test_a_moved_match_keeps_its_slot_length_and_status_and_only_its_table_changes(
    tournament, stage, tables
):
    broken, spare = tables
    match = _on(stage, broken, 10, duration=datetime.timedelta(minutes=20))
    version = match.version
    _swap(tournament, broken, spare, apply=True)
    match.refresh_from_db()
    assert match.version == version + 1
    assert match.duration == datetime.timedelta(minutes=20)
    assert match.status == Match.Status.SCHEDULED


def test_an_archived_tournament_refuses(tournament, stage, tables):
    broken, spare = tables
    match = _on(stage, broken, 10)
    tournament.is_archived = True
    tournament.save()
    with pytest.raises(TableSwapError):
        _swap(tournament, broken, spare, apply=True)
    match.refresh_from_db()
    assert match.field == broken


def test_bad_requests(tournament, stage, tables):
    broken, spare = tables
    with pytest.raises(TableSwapError):
        _swap(tournament, broken, broken)
    with pytest.raises(TableSwapError):
        _swap(tournament, broken, spare, mode="teleport")
    foreign = FieldFactory()
    with pytest.raises(TableSwapError):
        _swap(tournament, broken, foreign)
    with pytest.raises(TableSwapError):
        run_swap(tournament, broken, spare, datetime.datetime(2030, 1, 1, 9, 0))


def test_matches_of_leagues_the_caller_may_not_edit_are_refused(tournament, stage, tables):
    broken, spare = tables
    match = _on(stage, broken, 10)
    plan = _swap(tournament, broken, spare, apply=True, allowed=lambda m: False)
    assert plan.rows[0].status == REFUSED
    match.refresh_from_db()
    assert match.field == broken


def test_remaining_matches_skip_byes_and_cancelled(tournament, stage, tables):
    broken, _spare = tables
    _on(stage, broken, 10, status=Match.Status.CANCELLED)
    keep = _on(stage, broken, 10, 25)
    assert [m.pk for m in remaining_matches(tournament, broken, at(tournament, 9))] == [keep.pk]
