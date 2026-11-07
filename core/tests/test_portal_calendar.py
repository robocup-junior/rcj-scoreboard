"""W-7: a team's own calendar link, shown in and made from its portal."""

import pytest
from django.urls import reverse

from core.ical import links
from core.tests.factories import LeagueFactory, TeamFactory
from documents.portal import get_or_create_team_profile

pytestmark = pytest.mark.django_db


@pytest.fixture
def team(tournament):
    return TeamFactory(league=LeagueFactory(tournament=tournament))


def portal(team, token, name="team_portal_home"):
    return reverse(
        f"materials:{name}",
        kwargs={"slug": team.league.tournament.slug, "team_pk": team.pk, "token": token},
    )


def test_the_portal_offers_a_link_and_makes_it_on_request(client, team):
    token = get_or_create_team_profile(team).access_token
    html = client.get(portal(team, token)).content.decode()
    assert "Create calendar link" in html
    response = client.post(portal(team, token, "team_portal_calendar"), {"action": "create"})
    assert response.status_code == 302
    link = links.active_link(team.league.tournament, "team", team=team)
    assert link is not None
    html = client.get(portal(team, token)).content.decode()
    assert link.token in html and "Open in calendar app" in html


def test_a_wrong_portal_token_cannot_make_a_link(client, team):
    get_or_create_team_profile(team)
    response = client.post(portal(team, "nope", "team_portal_calendar"), {"action": "create"})
    assert response.status_code == 404
    assert links.active_link(team.league.tournament, "team", team=team) is None


def test_the_team_can_turn_its_link_off(client, team):
    token = get_or_create_team_profile(team).access_token
    client.post(portal(team, token, "team_portal_calendar"), {"action": "create"})
    client.post(portal(team, token, "team_portal_calendar"), {"action": "revoke"})
    assert links.active_link(team.league.tournament, "team", team=team) is None
