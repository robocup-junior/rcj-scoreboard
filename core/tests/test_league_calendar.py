"""The league page's calendar for the league's staff: cut to that league, refreshed with the same cut."""

import datetime
import json
import re

import pytest
from django.urls import reverse

from core.audience import empty
from core.models import TeamEvent
from core.tests.factories import FieldFactory, LeagueFactory, StageFactory, TeamFactory
from soccer.tests.scheduling_helpers import at, scheduled_match

pytestmark = pytest.mark.django_db


def _league_url(league):
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev}
    return reverse("tournament:league_detail", kwargs=kwargs)


def _calendar_data(body):
    """The ``cal-data`` of the page's calendar component."""
    found = re.search(r'<script id="cal-data" type="application/json">(.*?)</script>', body, re.S)
    return json.loads(found.group(1)) if found else None


def test_staff_league_page_shows_the_calendar_cut_to_that_league(host_client, tournament):
    ours = LeagueFactory(tournament=tournament, abbrev="SO", league_type="soccer")
    other = LeagueFactory(tournament=tournament, abbrev="OT", league_type="soccer")
    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    our_field = FieldFactory(tournament=tournament, name="Field 1")
    our_field.leagues.set([ours])
    other_field = FieldFactory(tournament=tournament, name="Field 2")
    other_field.leagues.set([other])
    room = FieldFactory(tournament=tournament, name="Room 1", group="room")
    FieldFactory(tournament=tournament, name="Room 2", group="room")
    mine = scheduled_match(StageFactory(league=ours), field=our_field, start=at(tournament, 9))
    scheduled_match(StageFactory(league=other), field=other_field, start=at(tournament, 9))
    our_team = TeamFactory(league=ours)
    other_team = TeamFactory(league=other)
    start = at(tournament, 12)

    def item(name, *, disciplines="", leagues=(), teams=(), rooms=()):
        event = TeamEvent.objects.create(
            tournament=tournament,
            name=name,
            disciplines=disciplines,
            starts_at=start,
            ends_at=start + datetime.timedelta(hours=1),
        )
        event.leagues.set(leagues)
        event.teams.set(teams)
        event.fields.set(rooms)

    item("Lunch")
    item("Soccer briefing", disciplines="soccer", rooms=[room])
    item("SO captains", leagues=[ours])
    item("SO photo", teams=[our_team])
    item("OT captains", leagues=[other])
    item("OT photo", teams=[other_team])
    item("Rescue briefing", disciplines="rescue", leagues=[rescue])

    body = host_client.get(_league_url(ours)).content.decode()
    panel = body.split('id="league-calendar"')[1]
    assert f'data-league-page="{ours.pk}"' in panel
    data = _calendar_data(body)
    assert [lg["abbrev"] for lg in data["leagues"]] == ["SO"]
    assert [m["id"] for m in data["matches"]] == [mine.pk]
    assert {t["league"] for t in data["teams"]} == {ours.pk}
    assert our_team.pk in {t["id"] for t in data["teams"]}
    expected = ["Lunch", "SO captains", "SO photo", "Soccer briefing"]
    assert sorted(e["name"] for e in data["events"]) == expected
    # Its fields and the rooms its items use; not the other league's field nor an unused room.
    assert sorted(t["name"] for t in data["tables"]) == ["Field 1", "Room 1"]
    # A refresh (after a move, a publish) asks for the same cut.
    refreshed = host_client.get(data["urls"]["data"]).json()
    assert [m["id"] for m in refreshed["matches"]] == [mine.pk]
    assert sorted(e["name"] for e in refreshed["events"]) == expected
    assert refreshed["urls"]["data"] == data["urls"]["data"]


def test_a_briefing_for_one_league_s_referees_stays_on_that_league_s_page(host_client, tournament):
    """Its scope columns name no league (they record team sections only): the audience does."""
    ours = LeagueFactory(tournament=tournament, abbrev="SO", league_type="soccer")
    other = LeagueFactory(tournament=tournament, abbrev="OT", league_type="soccer")
    start = at(tournament, 12)
    referees = {"kind": "referees", "discipline": "soccer", "all": False, "leagues": [other.pk]}
    TeamEvent.objects.create(
        tournament=tournament,
        name="OT referee briefing",
        starts_at=start,
        ends_at=start + datetime.timedelta(hours=1),
        audience={**empty(), "sections": [referees]},
    )

    def names(league):
        data = _calendar_data(host_client.get(_league_url(league)).content.decode())
        return [e["name"] for e in data["events"]]

    assert names(ours) == []
    assert names(other) == ["OT referee briefing"]


@pytest.mark.parametrize(
    ("role", "shown"),
    [("host", True), ("soccer.committee", True), ("rescue.committee", False), ("anon", False)],
)
def test_league_calendar_is_for_the_league_s_staff(client_for, public_tournament, role, shown):
    league = LeagueFactory(tournament=public_tournament, abbrev="SO", league_type="soccer")
    body = client_for(role).get(_league_url(league)).content.decode()
    assert ('id="league-calendar"' in body) == shown
    # Below the committee the read-only Schedule panel stays the league's calendar.
    assert ('id="league-schedule"' in body) == (not shown)
