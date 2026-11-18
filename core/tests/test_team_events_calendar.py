"""Team events on the calendar: rooms lane, table lane, draft styling, visibility (#435 E6)."""

import datetime

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.locations import room
from core.models import TeamEvent
from core.tests.factories import LeagueFactory, TeamFactory
from soccer.tests.scheduling_helpers import at, open_field

pytestmark = pytest.mark.django_db

SECRET = "Jury 2: private note"


def url(tournament, **query):
    base = reverse("tournament:calendar", kwargs={"slug": tournament.slug})
    # These tests are about the classic renderer (the new page is tested in test_calendar_app.py).
    query = {"classic": 1, **query}
    return base + "?" + "&".join(f"{k}={v}" for k, v in query.items())


def day(tournament):
    return url(tournament, view="day", date=tournament.start_date)


def event(tournament, *, teams=(), leagues=(), hour=10, **fields):
    defaults = {
        "name": "Interview",
        "starts_at": at(tournament, hour),
        "ends_at": at(tournament, hour, 15),
        "staff": SECRET,
    }
    where = fields.pop("room", "Room B")
    tables = [fields.pop("field")] if fields.get("field") else []
    fields.pop("field", None)
    if not tables and where:
        tables = [room(tournament, where)]
    row = TeamEvent.objects.create(tournament=tournament, **{**defaults, **fields})
    row.fields.set(tables)
    row.teams.set(teams)
    row.leagues.set(leagues)
    return row


@pytest.fixture
def team(league):
    return TeamFactory(league=league)


def test_a_room_event_gets_a_rooms_lane_and_the_staff_note_stays_out(
    host_client, tournament, league
):
    event(tournament, leagues=[league], name="Jury talk")
    html = host_client.get(day(tournament)).content.decode()
    assert "Jury talk" in html and "Room B" in html and "cal-team_event" in html
    assert SECRET not in html


def test_an_event_holding_a_table_sits_in_the_tables_lane(host_client, tournament, league):
    table = open_field(tournament, name="Table 7")
    event(tournament, leagues=[league], field=table, name="Challenge")
    html = host_client.get(day(tournament)).content.decode()
    assert "Table 7" in html and "Challenge" in html


def test_draft_and_cancelled_events_are_marked(host_client, tournament, league):
    event(tournament, leagues=[league], name="Plan")
    event(tournament, leagues=[league], name="Gone", hour=11, status="cancelled")
    html = host_client.get(day(tournament)).content.decode()
    assert "is-draft" in html and "is-cancelled" in html


def test_week_view_shows_one_band_per_day(host_client, tournament, league):
    for hour in (9, 10, 11):
        event(tournament, leagues=[league], hour=hour)
    html = host_client.get(url(tournament, view="week")).content.decode()
    assert "3 calendar items" in html


def test_the_editor_link_follows_edit_rights(client_for, tournament, league):
    row = event(tournament, leagues=[league])
    edit = reverse("tournament:team_event_edit", kwargs={"slug": tournament.slug, "pk": row.pk})
    assert edit in client_for("host").get(day(tournament)).content.decode()
    html = client_for("soccer.committee").get(day(tournament)).content.decode()
    assert "Interview" in html and edit in html  # a soccer committee edits a soccer league


def test_a_committee_does_not_see_other_sports_events(client_for, tournament):
    rescue = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RES")
    event(tournament, leagues=[rescue], name="Rescue interview")
    assert (
        "Rescue interview"
        not in client_for("soccer.committee").get(day(tournament)).content.decode()
    )
    assert "Rescue interview" in client_for("host").get(day(tournament)).content.decode()


def test_a_league_filter_hides_events_of_other_leagues(host_client, tournament, league):
    other = LeagueFactory(tournament=tournament, abbrev="OTH")
    event(tournament, leagues=[league], name="Mine")
    event(tournament, leagues=[other], name="Theirs", hour=11)
    html = host_client.get(
        url(tournament, view="day", date=tournament.start_date, league=league.pk)
    ).content.decode()
    assert "Mine" in html and "Theirs" not in html


def test_the_query_count_does_not_grow_with_events(host_client, tournament, league, team):
    event(tournament, leagues=[league], teams=[team])
    host_client.get(day(tournament))
    with CaptureQueriesContext(connection) as few:
        host_client.get(day(tournament))
    for index in range(25):
        start = at(tournament, 8) + datetime.timedelta(minutes=index * 20)
        event(
            tournament,
            leagues=[league],
            teams=[team],
            name=f"E{index}",
            room=f"Room {index % 4}",
            starts_at=start,
            ends_at=start + datetime.timedelta(minutes=15),
        )
    with CaptureQueriesContext(connection) as many:
        host_client.get(day(tournament))
    assert len(many) == len(few)


def test_a_mixed_league_and_sport_event_shows_in_each_leagues_view_and_counts_all_teams(
    client_for, host_client, tournament, league
):
    rescue = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RES")
    third = LeagueFactory(tournament=tournament, abbrev="THR")
    TeamFactory(league=league)
    TeamFactory(league=rescue)
    single = TeamFactory(league=third)
    row = event(
        tournament,
        leagues=[league, rescue],
        teams=[single],
        name="Joint recap",
        room="Hall",
        kind="recap",
    )
    edit = reverse("tournament:team_event_edit", kwargs={"slug": tournament.slug, "pk": row.pk})
    html = host_client.get(day(tournament)).content.decode()
    assert "Joint recap" in html and "3 teams" in html and edit in html
    for shown in (league, rescue, third):
        filtered = host_client.get(
            url(tournament, view="day", date=tournament.start_date, league=shown.pk)
        ).content.decode()
        assert "Joint recap" in filtered, shown.abbrev
    # Any committee involved edits it: a soccer committee has a soccer league in it.
    committee = client_for("soccer.committee").get(day(tournament)).content.decode()
    assert "Joint recap" in committee and edit in committee
