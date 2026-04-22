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
