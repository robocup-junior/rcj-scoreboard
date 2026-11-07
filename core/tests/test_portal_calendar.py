"""W-7: a team's own calendar link, shown in and made from its portal."""

import pytest
from django.urls import reverse

from core.ical import links
from core.tests.factories import LeagueFactory, TeamFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def team(tournament):
    return TeamFactory(league=LeagueFactory(tournament=tournament))


def portal(team, token, name="home"):
    return reverse(
        f"portal:{name}",
        kwargs={"slug": team.league.tournament.slug, "team_pk": team.pk, "token": token},
    )


def test_the_portal_offers_a_link_and_makes_it_on_request(client, team):
    token = team.portal.access_token
    html = client.get(portal(team, token)).content.decode()
    assert "Create calendar link" in html
    response = client.post(portal(team, token, "calendar"), {"action": "create"})
    assert response.status_code == 302
    link = links.active_link(team.league.tournament, "team", team=team)
    assert link is not None
    html = client.get(portal(team, token)).content.decode()
    assert link.token in html and "Open in calendar app" in html


def test_a_wrong_portal_token_cannot_make_a_link(client, team):
    response = client.post(portal(team, "nope", "calendar"), {"action": "create"})
    assert response.status_code == 404
    assert links.active_link(team.league.tournament, "team", team=team) is None


def test_the_team_can_turn_its_link_off(client, team):
    token = team.portal.access_token
    client.post(portal(team, token, "calendar"), {"action": "create"})
    client.post(portal(team, token, "calendar"), {"action": "revoke"})
    assert links.active_link(team.league.tournament, "team", team=team) is None
