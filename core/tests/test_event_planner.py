"""P-C16: the placement functions are pure; no database."""

import datetime

import pytest

from core.team_events import planner as ep

UTC = datetime.UTC


def t(hour, minute=0, day=7):
    return datetime.datetime(2026, 11, day, hour, minute, tzinfo=UTC)


def minutes(n):
    return datetime.timedelta(minutes=n)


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
