"""The hours of a table: stored windows on decided days, else the leagues' live default (P-C7)."""

import datetime
import json
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse

from core.calendar import availability
from core.calendar.hours import TournamentHours, effective_windows, league_window, move_text
from core.tests.factories import FieldFactory, LeagueFactory
from soccer.models import FieldAvailability, FieldHoursDay
from soccer.schedule import autoplace as scheduling
from soccer.schedule.occupancy import _build_preload
from soccer.tests.factories import FieldAvailabilityFactory, FieldHoursDayFactory
from soccer.tests.scheduling_helpers import at, pending_match, slot_25

pytestmark = pytest.mark.django_db

T = datetime.time


def day_window(league, start, end):
    league.day_starts_at, league.day_ends_at = start, end
    league.save()
    return league


@pytest.fixture
def day(tournament):
    return tournament.start_date


@pytest.fixture
def se(tournament):
    return day_window(LeagueFactory(tournament=tournament, abbrev="SE"), T(8), T(12))


@pytest.fixture
def sl(tournament):
    return day_window(LeagueFactory(tournament=tournament, abbrev="SL"), T(13), T(18))


def test_a_table_with_no_rows_follows_the_union_of_its_leagues_hours(tournament, se, sl, day):
    table = FieldFactory(tournament=tournament)
    assert effective_windows(table, day) == [(T(8), T(12)), (T(13), T(18))]


def test_a_table_listing_leagues_only_follows_those(tournament, se, sl, day):
    table = FieldFactory(tournament=tournament)
    table.leagues.set([sl])
    assert effective_windows(table, day) == [(T(13), T(18))]


def test_touching_and_overlapping_windows_are_merged(tournament, se, day):
    day_window(LeagueFactory(tournament=tournament, abbrev="XX"), T(12), T(15))
    day_window(LeagueFactory(tournament=tournament, abbrev="YY"), T(10), T(13))
    table = FieldFactory(tournament=tournament)
    assert effective_windows(table, day) == [(T(8), T(15))]


def test_a_league_without_hours_takes_the_tournaments(tournament, day):
    tournament.day_starts_at, tournament.day_ends_at = T(9), T(17)
    tournament.save()
    LeagueFactory(tournament=tournament)
    table = FieldFactory(tournament=tournament)
    assert effective_windows(table, day) == [(T(9), T(17))]


def test_with_no_league_the_tournaments_window_is_the_default(tournament, day):
    tournament.day_starts_at, tournament.day_ends_at = T(9), T(17)
    tournament.save()
    assert effective_windows(FieldFactory(tournament=tournament), day) == [(T(9), T(17))]


def test_no_hours_anywhere_means_no_default(tournament, day):
    LeagueFactory(tournament=tournament)
    assert effective_windows(FieldFactory(tournament=tournament), day) == []


def test_the_default_does_not_reach_beyond_the_tournament_days(tournament, se, day):
    table = FieldFactory(tournament=tournament)
    assert effective_windows(table, tournament.end_date + datetime.timedelta(days=1)) == []


def test_stored_windows_on_a_day_replace_the_default(tournament, se, sl, day):
    table = FieldFactory(tournament=tournament)
    FieldAvailabilityFactory(field=table, date=day, starts_at=T(10), ends_at=T(11))
    assert effective_windows(table, day) == [(T(10), T(11))]
    other = day + datetime.timedelta(days=1)
    assert effective_windows(table, other) == [(T(8), T(12)), (T(13), T(18))]


def test_a_marked_day_without_rows_is_closed(tournament, se, day):
    table = FieldFactory(tournament=tournament)
    FieldHoursDayFactory(field=table, date=day)
    assert effective_windows(table, day) == []


def test_league_window_is_none_without_hours(tournament):
    assert league_window(LeagueFactory(tournament=tournament), tournament.start_date) is None


def test_the_placement_clip_keeps_a_league_inside_its_own_hours(tournament, se, sl, day):
    table = FieldFactory(tournament=tournament)
    FieldAvailabilityFactory(field=table, date=day, starts_at=T(8), ends_at=T(20))
    reading = TournamentHours(tournament, [table])
    assert reading.windows(table, day) == [(T(8), T(20))]  # painted wider than both leagues
    assert reading.placement(table, se, day) == [(T(8), T(12))]
    assert reading.placement(table, sl, day) == [(T(13), T(18))]


def test_intersect():
    assert availability.intersect_windows([(T(8), T(12)), (T(13), T(18))], [(T(11), T(14))]) == [
        (T(11), T(12)),
        (T(13), T(14)),
    ]


# -- the scheduler reads it --------------------------------------------------------------


def _stage(league):
    from core.tests.factories import StageFactory

    return StageFactory(league=league, name="R1", stage_type="round_robin")


def test_a_new_table_is_scheduled_during_its_leagues_hours_with_no_rows(tournament, se):
    slot_25(tournament)
    table = FieldFactory(tournament=tournament)
    stage = _stage(se)
    match = pending_match(stage)
    state = _build_preload(stage)
    ((pitch, windows),) = state.eligible_fields
    assert pitch == table
    assert windows[0] == (at(tournament, 8), at(tournament, 12))
    assert scheduling._earliest_slot(match, state) == (at(tournament, 8), table)


def test_an_se_match_is_never_placed_at_14_on_a_table_for_se_and_sl(tournament, se, sl):
    slot_25(tournament)
    FieldFactory(tournament=tournament)
    stage = _stage(se)
    state = _build_preload(stage)
    spans = {(w[0].hour, w[1].hour) for _, ws in state.eligible_fields for w in ws}
    assert (13, 18) not in spans and (8, 12) in spans
    stage_sl = _stage(sl)
    spans_sl = {
        (w[0].hour, w[1].hour) for _, ws in _build_preload(stage_sl).eligible_fields for w in ws
    }
    assert (13, 18) in spans_sl and (8, 12) not in spans_sl


def test_a_painted_table_open_beyond_every_league_does_not_widen_a_league(tournament, se):
    slot_25(tournament)
    table = FieldFactory(tournament=tournament)
    FieldAvailabilityFactory(field=table, date=tournament.start_date, starts_at=T(6), ends_at=T(22))
    stage = _stage(se)
    state = _build_preload(stage)
    first = state.eligible_fields[0][1][0]
    assert first == (at(tournament, 8), at(tournament, 12))


# -- painting on a day nobody decided ---------------------------------------------------


def _paint(client, tournament, table, **extra):
    data = {
        "fields": [table.pk],
        "mode": "unavailable",
        "dates": [tournament.start_date.isoformat()],
        "start": "09:00",
        "end": "10:00",
        "digests": json.dumps({str(table.pk): TournamentHours(tournament, [table]).digest(table)}),
        "next": "/t/x/calendar/",
        **extra,
    }
    return client.post(reverse("tournament:calendar_paint", kwargs={"slug": tournament.slug}), data)


def _stored(table, day):
    return list(
        FieldAvailability.objects.filter(field=table, date=day)
        .order_by("starts_at")
        .values_list("starts_at", "ends_at")
    )


def test_painting_a_hole_stores_the_union_minus_that_hour(host_client, tournament, se, sl, day):
    table = FieldFactory(tournament=tournament)
    assert _paint(host_client, tournament, table).status_code == 302
    assert _stored(table, day) == [(T(8), T(9)), (T(10), T(12)), (T(13), T(18))]
    assert FieldHoursDay.objects.filter(field=table, date=day).exists()
    # The other days still follow the default.
    other = day + datetime.timedelta(days=1)
    assert not FieldHoursDay.objects.filter(field=table, date=other).exists()
    assert effective_windows(table, other) == [(T(8), T(12)), (T(13), T(18))]


def test_painting_a_whole_day_closed_keeps_it_closed(host_client, tournament, se, day):
    table = FieldFactory(tournament=tournament)
    _paint(host_client, tournament, table, start="00:00", end="23:55")
    assert _stored(table, day) == []
    assert effective_windows(table, day) == []


def test_a_day_decided_by_its_rows_alone_stays_closed_when_painted_empty(
    host_client, tournament, se, day
):
    # Rows written without a mark (a copy, a replay) decide the day; painting away its last
    # hour marks it, so it stays closed instead of falling back to the default.
    table = FieldFactory(tournament=tournament)
    FieldAvailabilityFactory(field=table, date=day, starts_at=T(9), ends_at=T(10))
    assert not FieldHoursDay.objects.filter(field=table, date=day).exists()
    _paint(host_client, tournament, table, start="09:00", end="10:00")
    assert _stored(table, day) == []
    assert FieldHoursDay.objects.filter(field=table, date=day).exists()
    assert effective_windows(table, day) == []


def test_seeding_is_audited_and_undo_returns_the_day_to_the_default(
    host_client, tournament, se, day
):
    from auditlog.models import LogEntry

    table = FieldFactory(tournament=tournament)
    response = host_client.post(
        reverse("tournament:calendar_paint", kwargs={"slug": tournament.slug}),
        {
            "fields": [table.pk],
            "mode": "unavailable",
            "dates": [day.isoformat()],
            "start": "09:00",
            "end": "10:00",
            "digests": json.dumps(
                {str(table.pk): TournamentHours(tournament, [table]).digest(table)}
            ),
        },
        headers={"Accept": "application/json"},
    )
    body = response.json()
    assert body["ok"]
    created = LogEntry.objects.filter(
        content_type__model="fieldhoursday", action=LogEntry.Action.CREATE
    )
    assert created.count() == 1
    assert LogEntry.objects.filter(
        content_type__model="fieldavailability", action=LogEntry.Action.CREATE
    ).exists()
    undo = body["undo"]
    assert json.loads(undo["snapshot"])[str(table.pk)][day.isoformat()] is None
    back = host_client.post(
        reverse("tournament:calendar_paint", kwargs={"slug": tournament.slug}),
        {"fields": [table.pk], **undo},
        headers={"Accept": "application/json"},
    )
    assert back.json()["ok"]
    assert _stored(table, day) == []
    assert not FieldHoursDay.objects.filter(field=table, date=day).exists()
    assert effective_windows(table, day) == [(T(8), T(12))]


@pytest.mark.parametrize(
    ("day", "hour", "text"),
    [
        (27, 10, "Sat 09:00 → 10:00 CET"),
        (26, 9, "Sat 09:00 → Fri 09:00 CET"),
        (28, 9, "Sat 09:00 CET → Sun 09:00 CEST"),  # the clocks change on 28 March
    ],
)
def test_a_move_names_its_zone_and_both_across_a_summer_time_change(day, hour, text):
    tz = ZoneInfo("Europe/Bratislava")
    old = datetime.datetime(2027, 3, 27, 9, tzinfo=tz)
    assert move_text(old, datetime.datetime(2027, 3, day, hour, tzinfo=tz)) == text
