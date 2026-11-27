"""Calendar items on the calendar: their locations, draft and cancelled, visibility (#435 E6)."""

import datetime
import re

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.fields.locations import room
from core.models import TeamEvent
from core.tests.factories import LeagueFactory, TeamFactory
from soccer.tests.scheduling_helpers import at, open_field

pytestmark = pytest.mark.django_db

SECRET = "Jury 2: private note"


def url(tournament, **query):
    base = reverse("tournament:calendar", kwargs={"slug": tournament.slug})
    return base + ("?" + "&".join(f"{k}={v}" for k, v in query.items()) if query else "")


def data(client, tournament):
    return client.get(reverse("tournament:calendar_data", kwargs={"slug": tournament.slug}))


def items(client, tournament):
    return {e["name"]: e for e in data(client, tournament).json()["events"]}


def row_state(html, row):
    """The state of ``row``'s line in the list view: show, grey or hide."""
    return re.search(rf'data-item="event:{row.pk}" data-state="(\w+)"', html).group(1)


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


def test_a_room_item_sits_in_its_rooms_column_and_the_staff_note_stays_out(
    host_client, tournament, league
):
    row = event(tournament, leagues=[league], name="Jury talk")
    response = data(host_client, tournament)
    got = response.json()
    columns = {t["id"]: t["name"] for t in got["tables"]}
    (shown,) = [e for e in got["events"] if e["name"] == "Jury talk"]
    assert [columns[pk] for pk in shown["locations"]] == ["Room B"]
    assert shown["table"] == row.fields.get().pk
    assert SECRET not in response.content.decode()
    assert SECRET not in host_client.get(url(tournament)).content.decode()


def test_an_item_holding_a_table_sits_in_the_tables_column(host_client, tournament, league):
    table = open_field(tournament, name="Table 7")
    event(tournament, leagues=[league], field=table, name="Challenge")
    shown = items(host_client, tournament)["Challenge"]
    assert shown["locations"] == [table.pk] and shown["held"] == [table.pk]


def test_draft_and_cancelled_items_are_marked(host_client, tournament, league):
    event(tournament, leagues=[league], name="Plan")
    event(tournament, leagues=[league], name="Gone", hour=11, status="cancelled")
    shown = items(host_client, tournament)
    assert shown["Plan"]["draft"] and not shown["Plan"]["cancelled"]
    assert shown["Gone"]["cancelled"] and shown["Gone"]["held"] == []


def test_the_editor_link_follows_edit_rights(client_for, tournament, league):
    row = event(tournament, leagues=[league])
    edit = reverse("tournament:team_event_edit", kwargs={"slug": tournament.slug, "pk": row.pk})
    assert items(client_for("host"), tournament)["Interview"]["url"] == edit
    # A soccer committee edits a soccer league's item.
    assert items(client_for("soccer.committee"), tournament)["Interview"]["url"] == edit


def test_a_committee_does_not_see_other_sports_items(client_for, tournament):
    rescue = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RES")
    event(tournament, leagues=[rescue], name="Rescue interview")
    assert "Rescue interview" not in items(client_for("soccer.committee"), tournament)
    assert "Rescue interview" in items(client_for("host"), tournament)


def test_a_league_link_hides_items_of_other_leagues(host_client, tournament, league):
    other = LeagueFactory(tournament=tournament, abbrev="OTH")
    mine = event(tournament, leagues=[league], name="Mine")
    theirs = event(tournament, leagues=[other], name="Theirs", hour=11)
    html = host_client.get(url(tournament, view="list", league=league.pk)).content.decode()
    assert (row_state(html, mine), row_state(html, theirs)) == ("show", "hide")


def test_the_query_count_does_not_grow_with_items(host_client, tournament, league, team):
    event(tournament, leagues=[league], teams=[team])
    host_client.get(url(tournament))
    with CaptureQueriesContext(connection) as few:
        host_client.get(url(tournament))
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
        host_client.get(url(tournament))
    assert len(many) == len(few)


def test_a_mixed_league_and_sport_item_shows_in_each_leagues_view_and_counts_all_teams(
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
    shown = items(host_client, tournament)["Joint recap"]
    assert (shown["teamCount"], shown["url"]) == (3, edit)
    for league_shown in (league, rescue, third):
        html = host_client.get(url(tournament, view="list", league=league_shown.pk))
        assert row_state(html.content.decode(), row) == "show", league_shown.abbrev
    # Any committee involved edits it: a soccer committee has a soccer league in it.
    assert items(client_for("soccer.committee"), tournament)["Joint recap"]["url"] == edit
