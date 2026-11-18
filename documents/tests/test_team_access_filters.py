"""The Team access search works with or without JavaScript: the page always renders every team
of the document's league, and ``?q=`` only seeds the box."""

from pathlib import Path

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, TeamFactory
from documents.tests.factories import seed_item
from tests.helpers import run_node

pytestmark = pytest.mark.django_db


def _url(tournament, league, document):
    return reverse(
        "documents:teams",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": document.pk},
    )


def test_the_query_seeds_the_box_and_every_team_of_the_league_stays_listed(host_client, tournament):
    league = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="R1")
    other = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="R2")
    document, _ = seed_item(league, "tdp")
    TeamFactory(league=league, name="Alpha rescue")
    TeamFactory(league=league, name="Beta rescue")
    TeamFactory(league=other, name="Alpha other league")
    response = host_client.get(_url(tournament, league, document), {"q": " ALPHA "})
    assert response.status_code == 200
    assert response.context["q"] == "ALPHA"
    assert [row["team"].name for row in response.context["rows"]] == ["Alpha rescue", "Beta rescue"]
    assert b'value="ALPHA"' in response.content
    assert b'data-search="beta rescue"' in response.content
    assert b'<tr id="team-filter-empty" hidden>' in response.content
    assert b"Alpha other league" not in response.content


def test_a_league_without_the_searched_team_still_lists_all_its_teams(host_client, tournament):
    league = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="R1")
    document, _ = seed_item(league, "tdp")
    TeamFactory(league=league)
    TeamFactory(league=league)
    unfiltered = host_client.get(_url(tournament, league, document), {})
    assert len(unfiltered.context["rows"]) == 2 and unfiltered.context["q"] == ""
    nothing = host_client.get(_url(tournament, league, document), {"q": "no matching team"})
    assert len(nothing.context["rows"]) == 2


def test_the_shipped_live_filter_widens_when_the_seeded_query_is_cleared():
    state = run_node(Path(__file__).parent / "js" / "team_access_filter.cjs")
    assert state["initial"] == [False, True]
    assert state["widened"] == [False, False]
    assert state["initialCount"] == "1 of 2 teams"
    assert state["count"] == "2"


def test_a_superscript_digit_in_a_posted_id_is_a_404_not_a_500(host_client, tournament):
    league = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="R1")
    document, _ = seed_item(league, "tdp")
    response = host_client.post(_url(tournament, league, document), {"team_pk": "²"})
    assert response.status_code == 404
