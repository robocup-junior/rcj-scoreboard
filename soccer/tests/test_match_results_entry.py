"""Integration tests for the results-entry grid (#28)."""

from urllib.parse import quote

import pytest
from django.urls import reverse

from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import Match
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


_URL_SAFE = "!$&'()*+,;=/~:@"


def _tournament_with_match(public=True):
    tournament = TournamentFactory(is_public=public)
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    home = TeamFactory(league=league)
    away = TeamFactory(league=league)
    match = MatchFactory(
        stage=stage,
        home_team=home,
        away_team=away,
        status=Match.Status.SCHEDULED,
    )
    return tournament, match


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


class TestResultsEntryURLs:
    def test_grid_url_reverses(self):
        tournament, _ = _tournament_with_match()
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        assert url == f"/t/{tournament.slug}/matches/enter/"

    def test_result_json_url_reverses(self):
        tournament, match = _tournament_with_match()
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        expected = f"/t/{tournament.slug}/matches/{quote(match.code, safe=_URL_SAFE)}/result.json"
        assert url == expected


class TestGridGet:
    def test_editor_sees_scheduled_match(self, client):
        tournament, match = _tournament_with_match()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url)
        assert response.status_code == 200
        assert match.code.encode() in response.content
        # Row carries submit URL + hidden version.
        submit_url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        assert f'data-submit-url="{submit_url}"'.encode() in response.content
        assert b'name="version"' in response.content

    def test_non_scheduled_matches_excluded(self, client):
        tournament, scheduled = _tournament_with_match()
        league = scheduled.stage.league
        completed = MatchFactory(
            stage=scheduled.stage,
            home_team=TeamFactory(league=league),
            away_team=TeamFactory(league=league),
            status=Match.Status.SCHEDULED,
        )
        Match.objects.filter(pk=completed.pk).update(status=Match.Status.COMPLETED)
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url)
        assert scheduled.code.encode() in response.content
        assert completed.code.encode() not in response.content


class TestGridPermissions:
    def test_anonymous_public_redirects_to_login(self, client):
        tournament, _ = _tournament_with_match(public=True)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url)
        assert response.status_code == 302
        assert "/accounts/login/" in response["Location"]

    def test_anonymous_private_404s(self, client):
        tournament, _ = _tournament_with_match(public=False)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url)
        assert response.status_code == 404

    def test_member_not_editor_forbidden(self, client):
        tournament, _ = _tournament_with_match(public=True)
        non_member = UserFactory()
        client.force_login(non_member)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url)
        assert response.status_code == 403
