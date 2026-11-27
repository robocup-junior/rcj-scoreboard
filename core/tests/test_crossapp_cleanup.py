"""Regressions from the cross-app refactor audit: reviewer nav for OnStage, the league picker's
setup note, the "Remind reviewers" scope and non-ASCII digits in ids."""

import pytest
from django.test import RequestFactory
from django.urls import resolve, reverse

from core.mail.compose_views import _limit_reviews
from core.models import League
from core.tests.factories import LeagueFactory, TournamentFactory
from core.views.league import _setup_summary
from core.web.context_processors import nav
from core.web.saved_filters import leagues_cleaner
from documents.tests.factories import DocumentFactory, ReviewerFactory

pytestmark = pytest.mark.django_db


def test_an_onstage_only_reviewer_gets_my_reviews_in_the_nav():
    tournament = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=tournament, league_type=League.Type.ONSTAGE)
    user = ReviewerFactory(league=league).user
    path = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    request = RequestFactory().get(path)
    request.user = user
    request.resolver_match = resolve(path)
    assert nav(request)["nav_my_reviews_url"] == reverse(
        "documents:my_reviews", kwargs={"slug": tournament.slug}
    )


def test_the_league_setup_note_counts_documents():
    league = LeagueFactory()
    DocumentFactory(league=league, name="A")
    DocumentFactory(league=league, name="B")
    assert any("2 documents" in part for part in _setup_summary(league))


class _View:
    def __init__(self, leagues):
        self._leagues = leagues

    def mail_leagues(self):
        return League.objects.filter(pk__in=[lg.pk for lg in self._leagues])


def test_remind_reviewers_without_a_league_means_the_callers_own_leagues():
    mine, theirs = LeagueFactory(), LeagueFactory()
    rule = {"reviews": {"leagues": [], "item": ""}}
    _limit_reviews(_View([mine]), rule)
    assert rule["reviews"]["leagues"] == [mine.pk]
    rule = {"reviews": {"leagues": [theirs.pk], "item": ""}}
    _limit_reviews(_View([mine]), rule)
    assert rule["reviews"]["leagues"] == []


def test_a_non_ascii_digit_is_not_a_league_id():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament)
    clean = leagues_cleaner(tournament)
    assert clean("²") is None
    assert clean(f"²,{league.pk}") == [league]
