"""Matches in closed hours (SSC-038) and the reason the hours start late (SSC-039).

A match placed before the opening ceremony cut the first day's hours stays where it is: the
Calendar outlines it, the to-do list asks to move it, and every hours notice names the ceremony.
"""

import datetime

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.scopes import StaffSnapshot
from core.setup import breaks as breaks_setup
from core.setup.todo import TodoContext, league_todo
from core.tests.factories import FieldFactory
from soccer.schedule.changes import ScheduleChangeError
from soccer.schedule.warnings import OUTSIDE_WINDOW
from soccer.tests.calendar_moves_helpers import Group, run_variants
from soccer.tests.schedule_changes_helpers import change, change_schedule
from soccer.tests.scheduling_helpers import at, open_field, pending_match, scheduled_match
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db

REASON = "It opens late because the Opening ceremony runs until 10:30."


def cut(stage):
    """A table, a match at 09:00 on the first day, then the opening ceremony 10:00-10:30,
    which cuts that day's hours to start at 10:30."""
    tournament = stage.league.tournament
    tournament.day_starts_at = datetime.time(8, 30)
    tournament.day_ends_at = datetime.time(17, 0)
    tournament.save()
    table = FieldFactory(tournament=tournament, name="Table 1")
    match = scheduled_match(stage, start=at(tournament, 9), field=table)
    created, errors = breaks_setup.create(tournament, {"opening": "10:00"})
    assert not errors and len(created) == 1
    return tournament, table, match


def _calendar_match(client, match):
    url = reverse("tournament:calendar_data", kwargs={"slug": match.stage.league.tournament.slug})
    data = client.get(url).json()
    return next(m for m in data["matches"] if m["kind"] == "match" and m["id"] == match.pk)


def _todo(match):
    league = match.stage.league
    ctx = TodoContext.load(
        league.tournament, staff=StaffSnapshot(everything=True), leagues=[league]
    )
    return [i for i in league_todo(league, ctx=ctx) if i.step == "outside_hours"]


def _a_match_left_before_the_ceremony_cut_is_flagged_on_the_calendar(host_client, cut):
    tournament, _table, match = cut
    item = _calendar_match(host_client, match)
    assert "does not fit inside one of the field's Hours" in item["problem"]
    assert REASON in item["problem"]
    # The list view shows the same notice on the row.
    url = reverse("tournament:calendar", kwargs={"slug": tournament.slug}) + "?view=list"
    assert "the Opening ceremony runs until 10:30" in host_client.get(url).content.decode()


def _a_match_inside_the_hours_carries_no_flag(host_client, cut):
    tournament, table, outside = cut
    inside = scheduled_match(outside.stage, start=at(tournament, 11), field=table)
    assert "problem" not in _calendar_match(host_client, inside)
    # Only the match in closed hours is a to-do.
    assert [i.title for i in _todo(inside)] == [f"{outside.code} is outside its field's hours"]


def _a_match_in_closed_hours_is_a_to_do_until_it_is_moved(cut):
    tournament, table, match = cut
    [item] = _todo(match)
    assert item.required and not item.done
    assert REASON in item.hint and "Move it into the field's hours." in item.hint
    change_schedule([change(match, table, at(tournament, 11))])
    assert _todo(match) == []


def _a_match_after_the_last_day_is_one_outside_dates_to_do_not_also_closed_hours(cut):
    tournament, _table, match = cut
    after = at(tournament, 9) + datetime.timedelta(
        days=(tournament.end_date - tournament.start_date).days + 1
    )
    with unlogged_writes("test data: a match placed after the last day"):
        type(match).objects.filter(pk=match.pk).update(scheduled_start=after)
    league = match.stage.league
    ctx = TodoContext.load(tournament, staff=StaffSnapshot(everything=True), leagues=[league])
    steps = [i.step for i in league_todo(league, ctx=ctx)]
    assert "outside_dates" in steps and "outside_hours" not in steps


def _a_manual_move_into_closed_hours_warns_names_the_ceremony_and_needs_acceptance(cut):
    tournament, table, _match = cut
    match = pending_match(_match.stage)
    with pytest.raises(ScheduleChangeError) as caught:
        change_schedule([change(match, table, at(tournament, 9, 30))])
    assert caught.value.needs_confirm and OUTSIDE_WINDOW in caught.value.confirm_kinds
    text = str(caught.value)
    assert "Table 1 is open" in text and "10:30-17:00" in text and REASON in text
    match.refresh_from_db()
    assert match.scheduled_start is None

    change_schedule([change(match, table, at(tournament, 9, 30))], confirmed_kinds={OUTSIDE_WINDOW})
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 30)
    entry = LogEntry.objects.filter(object_pk=str(match.pk)).latest("pk")
    assert OUTSIDE_WINDOW in entry.changes_dict["confirmed_red"][1]


def _the_award_ceremony_cut_names_the_ceremony_when_the_hours_end_early(stage):
    tournament = stage.league.tournament
    tournament.day_starts_at = datetime.time(8, 30)
    tournament.day_ends_at = datetime.time(17, 0)
    tournament.save()
    table = FieldFactory(tournament=tournament, name="Table 1")
    created, errors = breaks_setup.create(tournament, {"award": "15:00"})
    assert not errors and len(created) == 1
    match = pending_match(stage)
    last = datetime.datetime.combine(
        tournament.end_date, datetime.time(16), at(tournament, 9).tzinfo
    )
    with pytest.raises(ScheduleChangeError) as caught:
        change_schedule([change(match, table, last)])
    assert "It closes early because the Award / closing ceremony starts at 15:00." in str(
        caught.value
    )


def _hours_painted_by_hand_give_no_reason(stage):
    tournament = stage.league.tournament
    table = open_field(tournament, start=datetime.time(10, 30))
    match = pending_match(stage)
    for hour in (9, 20):
        with pytest.raises(ScheduleChangeError) as caught:
            change_schedule([change(match, table, at(tournament, hour))])
        text = str(caught.value)
        assert f"{table.name} is open" in text and "10:30-12:00" in text and "because" not in text


def _a_ceremony_moved_after_the_cut_gives_no_stale_reason(host_client, cut):
    tournament, _table, match = cut
    ceremony = tournament.team_events.get(name__icontains="opening")
    ceremony.starts_at += datetime.timedelta(hours=5)
    ceremony.ends_at += datetime.timedelta(hours=5)
    ceremony.save()
    problem = _calendar_match(host_client, match)["problem"]
    assert "does not fit inside one of the field's Hours" in problem
    assert "because" not in problem


def _a_cut_that_closes_the_whole_day_names_the_ceremony(stage):
    from soccer.models import FieldAvailability

    tournament = stage.league.tournament
    table = FieldFactory(tournament=tournament, name="Table 1")
    last = tournament.end_date
    FieldAvailability.objects.create(
        field=table, date=last, starts_at=datetime.time(16), ends_at=datetime.time(17)
    )
    created, errors = breaks_setup.create(tournament, {"award": "15:00"})
    assert not errors and len(created) == 1
    match = pending_match(stage)
    late = datetime.datetime.combine(last, datetime.time(16), at(tournament, 9).tzinfo)
    with pytest.raises(ScheduleChangeError) as caught:
        change_schedule([change(match, table, late)])
    assert "has no hours on" in str(caught.value)
    assert "It closes early because the Award / closing ceremony starts at 15:00." in str(
        caught.value
    )


def _people_who_only_view_the_schedule_get_no_flag(schedule_viewer_for, cut):
    tournament, _table, match = cut
    assert "problem" not in _calendar_match(schedule_viewer_for(tournament), match)


def test_closed_hours_flags(host_client, stage, schedule_viewer_for, host):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            _the_award_ceremony_cut_names_the_ceremony_when_the_hours_end_early,
            _hours_painted_by_hand_give_no_reason,
            _a_cut_that_closes_the_whole_day_names_the_ceremony,
            Group(
                "cut",
                [
                    _a_match_left_before_the_ceremony_cut_is_flagged_on_the_calendar,
                    _a_match_inside_the_hours_carries_no_flag,
                    _a_match_in_closed_hours_is_a_to_do_until_it_is_moved,
                    _a_match_after_the_last_day_is_one_outside_dates_to_do_not_also_closed_hours,
                    _a_manual_move_into_closed_hours_warns_names_the_ceremony_and_needs_acceptance,
                    _a_ceremony_moved_after_the_cut_gives_no_stale_reason,
                    _people_who_only_view_the_schedule_get_no_flag,
                ],
            ),
        ],
        host_client=host_client,
        host=host,
        stage=stage,
        schedule_viewer_for=schedule_viewer_for,
        lazy={"cut": cut},
    )
