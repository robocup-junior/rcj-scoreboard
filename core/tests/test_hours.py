"""The hours of a table: stored windows on decided days, else the leagues' live default (P-C7)."""

import datetime
import json
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse

from core.calendar import availability
from core.calendar.hours import TournamentHours, effective_windows, move_text
from core.tests.factories import FieldFactory, LeagueFactory
from soccer.models import FieldAvailability, FieldHoursDay
from soccer.tests.factories import FieldAvailabilityFactory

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


def test_intersect():
    assert availability.intersect_windows([(T(8), T(12)), (T(13), T(18))], [(T(11), T(14))]) == [
        (T(11), T(12)),
        (T(13), T(14)),
    ]


# -- the scheduler reads it --------------------------------------------------------------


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
