"""Helpers shared between tests, moved out of ``test_landing``."""

from django.urls import reverse

from core.tests.factories import TournamentFactory, make_rescue_league
from documents.tests.factories import ReviewerFactory


def _reviewer(tournament=None):
    tournament = tournament or TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    return ReviewerFactory(league=league).user, tournament, league


def _my_reviews(tournament):
    return reverse("documents:my_reviews", kwargs={"slug": tournament.slug})
