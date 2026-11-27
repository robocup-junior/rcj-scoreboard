"""P-C16: the placement functions are pure; no database."""

import datetime

import pytest

from core.team_events import planner as ep

UTC = datetime.UTC


def t(hour, minute=0, day=7):
    return datetime.datetime(2026, 11, day, hour, minute, tzinfo=UTC)


def minutes(n):
    return datetime.timedelta(minutes=n)


def test_align_up_to_five_minutes():
    assert ep.align_up(t(9, 1)) == t(9, 5)
    assert ep.align_up(t(9, 5)) == t(9, 5)
    assert ep.align_up(t(9, 56)) == t(10, 0)


def test_once_goes_where_it_was_dragged_else_at_the_first_open_hour():
    assert ep.place_once(t(8), minutes(60)) == [ep.Slot(t(8), t(9))]
    assert ep.place_once(t(8), minutes(30), drag_start=t(14))[0].start == t(14)


def test_instances_on_consecutive_days_then_one_after_the_other():
    days = [datetime.date(2026, 11, 7), datetime.date(2026, 11, 8)]
    got = ep.place_instances(days, 2, minutes(60), start_time=datetime.time(12), tz=UTC)
    assert [(s.start, s.end) for s in got] == [
        (t(12, day=7), t(13, day=7)),
        (t(12, day=8), t(13, day=8)),
    ]
    three = ep.place_instances(days, 3, minutes(60), start_time=datetime.time(12), tz=UTC)
    assert three[2].start == t(13, day=8) and three[2].index == 2
    assert ep.place_instances(days, 0, minutes(60), start_time=datetime.time(12), tz=UTC) == []


def test_twelve_interviews_run_back_to_back_on_one_table():
    got = ep.place_per_team(list(range(12)), minutes(10), start=t(9), resources=["T6"])
    assert [s.start for s in got] == [t(9) + minutes(10 * i) for i in range(12)]
    assert {s.resource for s in got} == {"T6"}


def test_a_team_busy_with_a_match_is_placed_after_it_with_the_transition_clear():
    # Team 0 plays 09:00-09:40: its slot starts at 09:55 (15 min transition); team 1 follows it.
    got = ep.place_per_team(
        [0, 1],
        minutes(10),
        start=t(9),
        resources=["T6"],
        busy_by_team={0: [(t(9), t(9, 40))]},
        transition=minutes(15),
    )
    by_team = {s.team: s for s in got}
    assert by_team[0].start == t(9, 55)
    assert by_team[1].start == t(10, 5)  # slots run back to back across the busy gap


def test_slots_never_overlap_on_one_table_or_an_occupied_one():
    got = ep.place_per_team(
        [0, 1], minutes(10), start=t(9), resources=["T6"], occupied={"T6": [(t(9), t(9, 30))]}
    )
    assert [s.start for s in got] == [t(9, 30), t(9, 40)]


def test_two_tables_run_side_by_side():
    got = ep.place_per_team([0, 1, 2, 3], minutes(10), start=t(9), resources=["T6", "T7"])
    assert [(s.resource, s.start) for s in got] == [
        ("T6", t(9)),
        ("T7", t(9)),
        ("T6", t(9, 10)),
        ("T7", t(9, 10)),
    ]


def test_a_slot_that_finds_no_start_is_placed_at_the_cursor():
    forever = {
        "T6": [
            (
                t(0),
                t(
                    23,
                    59,
                )
                + datetime.timedelta(days=5),
            )
        ]
    }
    got = ep.place_per_team([0], minutes(10), start=t(9), resources=["T6"], occupied=forever)
    assert got[0].start == t(9)


@pytest.mark.django_db
def test_an_item_starts_when_the_chosen_tables_open_not_at_nine(tournament):
    import datetime as dt

    from core.team_events import plan as event_plan
    from core.tests.factories import FieldFactory
    from soccer.tests.factories import FieldAvailabilityFactory

    table = FieldFactory(tournament=tournament, name="Table 1")
    FieldAvailabilityFactory(
        field=table, date=tournament.start_date, starts_at=dt.time(10), ends_at=dt.time(16)
    )
    params = event_plan.Params(mode="once", day=tournament.start_date, tables=(table.pk,))
    [item] = event_plan.place(tournament, params)
    assert item["start"].hour == 10
    plain = event_plan.Params(mode="once", day=tournament.start_date)
    assert event_plan.place(tournament, plain)[0]["start"].hour == 9  # no table: the old default


@pytest.mark.django_db
def test_first_open_follows_the_default_hours_and_the_earliest_table(tournament):
    import datetime as dt

    from core.calendar.hours import first_open
    from core.tests.factories import FieldFactory, LeagueFactory

    league = LeagueFactory(tournament=tournament)
    league.day_starts_at, league.day_ends_at = dt.time(8, 30), dt.time(12)
    league.save()
    a = FieldFactory(tournament=tournament, name="Table 1")
    assert first_open(tournament, [a], tournament.start_date) == dt.time(8, 30)
    assert first_open(tournament, [], tournament.start_date) is None
