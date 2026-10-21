"""Regression tests for the shared team self-service portal foundation
(rescue/portal.py) -- token resolution, tournament/team scoping, and the
portal home page shell that the document/survey/cabinet slices extend.
"""

import pytest
from django.urls import reverse

from core.tests.factories import TeamFactory, TournamentFactory
from rescue.models import RescueTeamProfile
from rescue.portal import get_or_create_team_profile, team_portal_url
from rescue.tests.test_views import _rescue_league

pytestmark = pytest.mark.django_db


def _portal_url(tournament, team, token):
    return reverse(
        "rescue:team_portal_home",
        kwargs={"slug": tournament.slug, "team_pk": team.pk, "token": token},
    )


def test_get_or_create_team_profile_creates_once():
    tournament = TournamentFactory()
    league = _rescue_league(tournament)
    team = TeamFactory(league=league)

    profile = get_or_create_team_profile(team)
    assert isinstance(profile, RescueTeamProfile)
    assert RescueTeamProfile.objects.filter(team=team).count() == 1

    same = get_or_create_team_profile(team)
    assert same.pk == profile.pk


def test_regenerate_token_invalidates_old_link():
    tournament = TournamentFactory()
    team = TeamFactory(league=_rescue_league(tournament))
    profile = get_or_create_team_profile(team)
    old_token = profile.access_token

    profile.regenerate_token()
    assert profile.access_token != old_token
    assert not RescueTeamProfile.objects.filter(access_token=old_token).exists()


def test_portal_home_renders_for_valid_token(client):
    tournament = TournamentFactory(is_public=False)
    team = TeamFactory(league=_rescue_league(tournament), name="Alpha")
    profile = get_or_create_team_profile(team)

    resp = client.get(_portal_url(tournament, team, profile.access_token))
    assert resp.status_code == 200
    assert b"Alpha" in resp.content


def test_portal_home_works_on_private_tournament_without_login(client):
    """The token is the entire security boundary -- unlike every other
    Rescue page, portal access must not depend on tournament visibility or
    an authenticated session (mirrors the source CMS's team-token routes)."""
    tournament = TournamentFactory(is_public=False)
    team = TeamFactory(league=_rescue_league(tournament))
    profile = get_or_create_team_profile(team)

    resp = client.get(_portal_url(tournament, team, profile.access_token))
    assert resp.status_code == 200


def test_portal_home_404s_for_wrong_token(client):
    tournament = TournamentFactory(is_public=True)
    team = TeamFactory(league=_rescue_league(tournament))
    get_or_create_team_profile(team)

    resp = client.get(_portal_url(tournament, team, "not-the-real-token"))
    assert resp.status_code == 404


def test_portal_home_404s_for_team_in_a_different_tournament(client):
    tournament_a = TournamentFactory(is_public=True)
    tournament_b = TournamentFactory(is_public=True)
    team = TeamFactory(league=_rescue_league(tournament_a))
    profile = get_or_create_team_profile(team)

    resp = client.get(_portal_url(tournament_b, team, profile.access_token))
    assert resp.status_code == 404


def test_team_portal_url_builds_absolute_link(rf):
    tournament = TournamentFactory()
    team = TeamFactory(league=_rescue_league(tournament))
    request = rf.get("/")
    request.META["HTTP_HOST"] = "testserver"

    url = team_portal_url(request, team)
    profile = RescueTeamProfile.objects.get(team=team)
    assert profile.access_token in url
    assert tournament.slug in url
