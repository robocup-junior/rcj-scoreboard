import pytest
from django.urls import reverse

from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.tests.factories import LeagueInspectionProfileFactory

pytestmark = pytest.mark.django_db


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


def _url(league):
    return reverse(
        "soccer:inspection_dashboard",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )


def test_dashboard_lists_teams_and_creates_robots(client):
    profile = LeagueInspectionProfileFactory(robots_per_team=2)
    league = profile.league
    team = TeamFactory(league=league)
    client.force_login(_editor(league.tournament))
    resp = client.get(_url(league))
    assert resp.status_code == 200
    assert team.name.encode() in resp.content
    # Visiting the dashboard ensures robots exist for the team.
    assert team.robots.count() == 2


def test_dashboard_anonymous_redirected(client):
    # Visibility runs before auth (core/mixins.py): an anonymous request to a
    # PRIVATE tournament returns 404, not a login redirect. To exercise the
    # login-redirect path the plan intends, the tournament must be public.
    league = LeagueFactory(tournament=TournamentFactory(is_public=True))
    LeagueInspectionProfileFactory(league=league)
    resp = client.get(_url(league))
    assert resp.status_code in (301, 302)
    assert "/accounts/login" in resp["Location"]
