"""The hours of a table: stored windows on decided days, else the leagues' live default (P-C7)."""

import datetime
import json
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse

from core.calendar import availability
from core.calendar.hours import TournamentHours, league_window, move_text
from core.tests.factories import FieldFactory, LeagueFactory
from core.tests.hours_helpers import effective_windows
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


@pytest.mark.sweep  # every line it runs is covered by the other tests of the file's area
def test_the_hours_of_a_table(tournament, day):
    other_day = day + datetime.timedelta(days=1)
    nothing = LeagueFactory(tournament=tournament)
    table = FieldFactory(tournament=tournament)
    assert league_window(nothing) is None
    assert effective_windows(table, day) == [], "no hours anywhere means no default"

    # A league without hours takes the tournament's; so does a table with no league.
    tournament.day_starts_at, tournament.day_ends_at = T(9), T(17)
    tournament.save()
    assert effective_windows(table, day) == [(T(9), T(17))]
    nothing.delete()
    assert effective_windows(table, day) == [(T(9), T(17))]
    tournament.day_starts_at = tournament.day_ends_at = None
    tournament.save()

    se = day_window(LeagueFactory(tournament=tournament, abbrev="SE"), T(8), T(12))
    sl = day_window(LeagueFactory(tournament=tournament, abbrev="SL"), T(13), T(18))
    # A table with no rows follows the union of its leagues' hours, or only those it lists.
    assert effective_windows(table, day) == [(T(8), T(12)), (T(13), T(18))]
    only_sl = FieldFactory(tournament=tournament)
    only_sl.leagues.set([sl])
    assert effective_windows(only_sl, day) == [(T(13), T(18))]
    # Touching and overlapping windows are merged.
    xx = day_window(LeagueFactory(tournament=tournament, abbrev="XX"), T(12), T(15))
    yy = day_window(LeagueFactory(tournament=tournament, abbrev="YY"), T(10), T(13))
    merged = FieldFactory(tournament=tournament)
    merged.leagues.set([se, xx, yy])
    assert effective_windows(merged, day) == [(T(8), T(15))]
    # The default does not reach beyond the tournament days.
    assert effective_windows(table, tournament.end_date + datetime.timedelta(days=1)) == []

    # Stored windows on a day replace the default; a marked day without rows is closed.
    stored = FieldFactory(tournament=tournament)
    stored.leagues.set([se, sl])
    FieldAvailabilityFactory(field=stored, date=day, starts_at=T(10), ends_at=T(11))
    assert effective_windows(stored, day) == [(T(10), T(11))]
    assert effective_windows(stored, other_day) == [(T(8), T(12)), (T(13), T(18))]
    FieldHoursDayFactory(field=stored, date=other_day)
    assert effective_windows(stored, other_day) == []

    # The placement clip keeps a league inside its own hours.
    painted = FieldFactory(tournament=tournament)
    painted.leagues.set([se, sl])
    FieldAvailabilityFactory(field=painted, date=day, starts_at=T(8), ends_at=T(20))
    reading = TournamentHours(tournament, [painted])
    assert reading.windows(painted, day) == [(T(8), T(20))]  # painted wider than both leagues
    assert reading.placement(painted, se, day) == [(T(8), T(12))]
    assert reading.placement(painted, sl, day) == [(T(13), T(18))]


def test_intersect():
    assert availability.intersect_windows([(T(8), T(12)), (T(13), T(18))], [(T(11), T(14))]) == [
        (T(11), T(12)),
        (T(13), T(14)),
    ]


# -- the scheduler reads it --------------------------------------------------------------


def _stage(league):
    from core.tests.factories import StageFactory

    return StageFactory(league=league, name="R1", stage_type="round_robin")


@pytest.mark.sweep  # every line it runs is covered by the other tests of the file's area
def test_the_scheduler_places_a_league_only_inside_its_own_hours(tournament, se, sl):
    slot_25(tournament)
    table = FieldFactory(tournament=tournament)
    stage = _stage(se)
    match = pending_match(stage)
    state = _build_preload(stage)
    ((pitch, windows),) = state.eligible_fields
    assert pitch == table
    assert windows[0] == (at(tournament, 8), at(tournament, 12))
    assert scheduling._earliest_slot(match, state) == (at(tournament, 8), table)
    # An SE match is never placed at 14 on a table for SE and SL.
    spans = {(w[0].hour, w[1].hour) for _, ws in state.eligible_fields for w in ws}
    assert (13, 18) not in spans and (8, 12) in spans
    stage_sl = _stage(sl)
    spans_sl = {
        (w[0].hour, w[1].hour) for _, ws in _build_preload(stage_sl).eligible_fields for w in ws
    }
    assert (13, 18) in spans_sl and (8, 12) not in spans_sl
    # A table painted open beyond every league does not widen a league.
    FieldAvailabilityFactory(field=table, date=tournament.start_date, starts_at=T(6), ends_at=T(22))
    first = _build_preload(stage).eligible_fields[0][1][0]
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


def test_painting_hours_on_a_day_nobody_decided(host_client, tournament, se, sl, day):
    other = day + datetime.timedelta(days=1)
    # A hole stores the union minus that hour; the other days still follow the default.
    table = FieldFactory(tournament=tournament)
    assert _paint(host_client, tournament, table).status_code == 302
    assert _stored(table, day) == [(T(8), T(9)), (T(10), T(12)), (T(13), T(18))]
    assert FieldHoursDay.objects.filter(field=table, date=day).exists()
    assert not FieldHoursDay.objects.filter(field=table, date=other).exists()
    assert effective_windows(table, other) == [(T(8), T(12)), (T(13), T(18))]

    # A whole day painted closed stays closed.
    closed = FieldFactory(tournament=tournament)
    _paint(host_client, tournament, closed, start="00:00", end="23:55")
    assert _stored(closed, day) == []
    assert effective_windows(closed, day) == []

    # Rows written without a mark (a copy, a replay) decide the day; painting away its last
    # hour marks it, so it stays closed instead of falling back to the default.
    decided = FieldFactory(tournament=tournament)
    FieldAvailabilityFactory(field=decided, date=day, starts_at=T(9), ends_at=T(10))
    assert not FieldHoursDay.objects.filter(field=decided, date=day).exists()
    _paint(host_client, tournament, decided, start="09:00", end="10:00")
    assert _stored(decided, day) == []
    assert FieldHoursDay.objects.filter(field=decided, date=day).exists()
    assert effective_windows(decided, day) == []

    # Seeding is audited, and undo returns the day to the default.
    from auditlog.models import LogEntry

    created = LogEntry.objects.filter(
        content_type__model="fieldhoursday", action=LogEntry.Action.CREATE
    )
    before = created.count()
    audited = FieldFactory(tournament=tournament)
    paint_url = reverse("tournament:calendar_paint", kwargs={"slug": tournament.slug})
    digest = TournamentHours(tournament, [audited]).digest(audited)
    response = host_client.post(
        paint_url,
        {
            "fields": [audited.pk],
            "mode": "unavailable",
            "dates": [day.isoformat()],
            "start": "09:00",
            "end": "10:00",
            "digests": json.dumps({str(audited.pk): digest}),
        },
        headers={"Accept": "application/json"},
    )
    body = response.json()
    assert body["ok"]
    assert created.count() == before + 1
    assert LogEntry.objects.filter(
        content_type__model="fieldavailability", action=LogEntry.Action.CREATE
    ).exists()
    undo = body["undo"]
    assert json.loads(undo["snapshot"])[str(audited.pk)][day.isoformat()] is None
    back = host_client.post(
        paint_url, {"fields": [audited.pk], **undo}, headers={"Accept": "application/json"}
    )
    assert back.json()["ok"]
    assert _stored(audited, day) == []
    assert not FieldHoursDay.objects.filter(field=audited, date=day).exists()
    assert effective_windows(audited, day) == [(T(8), T(12)), (T(13), T(18))]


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
