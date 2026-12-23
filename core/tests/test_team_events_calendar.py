"""Calendar items on the calendar: their locations, draft and cancelled, visibility (#435 E6)."""

import re

import pytest
from django.urls import reverse

from core.fields.locations import room
from core.models import TeamEvent
from core.tests.factories import LeagueFactory, TeamFactory
from soccer.tests.scheduling_helpers import at, open_field

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]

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


def test_calendar_items_sit_in_their_locations_with_their_state_and_edit_rights(
    client_for, host_client, tournament, league
):
    """One world: where an item sits, draft and cancelled marks, the editor link per role, the
    other sports' items, the league filter and a mixed league/sport item, and no staff note."""
    other = LeagueFactory(tournament=tournament, abbrev="OTH")
    rescue = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RES")
    third = LeagueFactory(tournament=tournament, abbrev="THR")
    TeamFactory(league=league)
    TeamFactory(league=rescue)
    single = TeamFactory(league=third)
    row = event(tournament, leagues=[league], name="Jury talk")
    table = open_field(tournament, name="Table 7")
    event(tournament, leagues=[league], field=table, name="Challenge")
    event(tournament, leagues=[league], name="Plan", hour=12)
    event(tournament, leagues=[league], name="Gone", hour=11, status="cancelled")
    event(tournament, leagues=[rescue], name="Rescue interview", hour=13)
    mine = event(tournament, leagues=[league], name="Mine", hour=14)
    theirs = event(tournament, leagues=[other], name="Theirs", hour=14)
    joint = event(
        tournament,
        leagues=[league, rescue],
        teams=[single],
        name="Joint recap",
        room="Hall",
        kind="recap",
        hour=15,
    )

    response = data(host_client, tournament)
    got = response.json()
    columns = {t["id"]: t["name"] for t in got["tables"]}
    shown = {e["name"]: e for e in got["events"]}
    # A room item sits in its room's column; a table item in the table's column.
    assert [columns[pk] for pk in shown["Jury talk"]["locations"]] == ["Room B"]
    assert shown["Jury talk"]["table"] == row.fields.get().pk
    assert shown["Challenge"]["locations"] == [table.pk] and shown["Challenge"]["held"] == [
        table.pk
    ]
    # Draft and cancelled items are marked.
    assert shown["Plan"]["draft"] and not shown["Plan"]["cancelled"]
    assert shown["Gone"]["cancelled"] and shown["Gone"]["held"] == []
    # A cancelled item stays in the data, faded and not draggable; double-click still edits it.
    assert shown["Gone"]["edit"] is False and shown["Gone"]["url"]
    # The editor link follows edit rights; a committee does not see other sports' items.
    edit = reverse("tournament:team_event_edit", kwargs={"slug": tournament.slug, "pk": row.pk})
    assert shown["Jury talk"]["url"] == edit
    committee = items(client_for("soccer.committee"), tournament)
    assert committee["Jury talk"]["url"] == edit
    assert "Rescue interview" in shown and "Rescue interview" not in committee
    # A mixed league and sport item counts all its teams, and any committee involved edits it.
    joint_edit = reverse(
        "tournament:team_event_edit", kwargs={"slug": tournament.slug, "pk": joint.pk}
    )
    assert (shown["Joint recap"]["teamCount"], shown["Joint recap"]["url"]) == (3, joint_edit)
    assert committee["Joint recap"]["url"] == joint_edit

    # A league link hides the items of other leagues; a mixed item shows in each of its leagues.
    html = host_client.get(url(tournament, view="list", league=league.pk)).content.decode()
    assert (row_state(html, mine), row_state(html, theirs)) == ("show", "hide")
    assert row_state(html, joint) == "show"
    for league_shown in (rescue, third):
        html = host_client.get(url(tournament, view="list", league=league_shown.pk))
        assert row_state(html.content.decode(), joint) == "show", league_shown.abbrev

    # The staff note stays out of the data and the page.
    assert SECRET not in response.content.decode()
    assert SECRET not in html.content.decode()
