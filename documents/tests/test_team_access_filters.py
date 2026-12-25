"""The Team access search works with or without JavaScript: the page always renders every team
of the document's league, and ``?q=`` only seeds the box."""

import pytest

from core.tests.factories import LeagueFactory, TeamFactory
from documents.tests.factories import seed_item
from tests.helpers import url

pytestmark = pytest.mark.django_db


def test_the_query_only_seeds_the_box_and_a_bad_posted_id_is_a_404(host_client, tournament):
    league = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="R1")
    other = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="R2")
    document, _ = seed_item(league, "tdp")
    TeamFactory(league=league, name="Alpha rescue")
    TeamFactory(league=league, name="Beta rescue")
    TeamFactory(league=other, name="Alpha other league")
    response = host_client.get(url("documents:teams", document), {"q": " ALPHA "})
    assert response.status_code == 200
    assert response.context["q"] == "ALPHA"
    assert [row["team"].name for row in response.context["rows"]] == ["Alpha rescue", "Beta rescue"]
    assert b'value="ALPHA"' in response.content
    assert b'data-search="beta rescue"' in response.content
    assert b'<tr id="team-filter-empty" hidden>' in response.content
    assert b"Alpha other league" not in response.content

    unfiltered = host_client.get(url("documents:teams", document), {})
    assert len(unfiltered.context["rows"]) == 2 and unfiltered.context["q"] == ""

    response = host_client.post(url("documents:teams", document), {"team_pk": "²"})
    assert response.status_code == 404
