"""Regression tests for the shared team self-service portal foundation
(rescue/portal.py) -- token resolution, tournament/team scoping, and the
portal home page shell that the document/survey/cabinet slices extend.
"""

import json

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.tests.factories import TeamFactory, TournamentFactory
from rescue.models import RescueTeamProfile
from rescue.portal import get_or_create_team_profile, team_portal_url
from rescue.tests.test_views import _rescue_league
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


def _portal_url(tournament, team, token):
    return reverse(
        "rescue:team_portal_home",
        kwargs={"slug": tournament.slug, "team_pk": team.pk, "token": token},
    )


def test_portal_home_renders_for_valid_token(client):
    tournament = TournamentFactory(is_public=False)
    team = TeamFactory(league=_rescue_league(tournament), name="Alpha")
    profile = get_or_create_team_profile(team)

    resp = client.get(_portal_url(tournament, team, profile.access_token))
    assert resp.status_code == 200
    assert b"Alpha" in resp.content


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


def test_regenerate_logs_link_issued_without_tokens(client):
    tournament = TournamentFactory(is_public=False)
    team = TeamFactory(league=_rescue_league(tournament))
    actor = make_caller("host", tournament)
    client.force_login(actor)
    profile = get_or_create_team_profile(team)
    old_token = profile.access_token
    entries = LogEntry.objects.get_for_object(profile)
    watermark = entries.latest("pk").pk

    response = client.post(
        reverse(
            "rescue:team_portal_regenerate",
            kwargs={"slug": tournament.slug, "team_pk": team.pk},
        )
    )

    assert response.status_code == 302
    profile.refresh_from_db()
    assert profile.access_token != old_token
    entry = entries.get(pk__gt=watermark)
    assert entry.action == LogEntry.Action.UPDATE
    assert entry.actor == actor
    assert entry.additional_data["tournament_id"] == tournament.pk
    assert entry.additional_data["event"] == "link_issued"
    logged = json.dumps(
        [entry.changes, entry.additional_data, entry.serialized_data, entry.object_repr]
    )
    assert old_token not in logged
    assert profile.access_token not in logged
