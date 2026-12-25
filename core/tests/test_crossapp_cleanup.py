"""Regressions from the cross-app refactor audit: reviewer nav for OnStage, the league picker's
setup note, the "Remind reviewers" scope and non-ASCII digits in ids."""

import pytest

from core.mail.compose_views import _limit_reviews
from core.models import League
from core.tests.factories import LeagueFactory

pytestmark = pytest.mark.django_db


class _View:
    def __init__(self, leagues):
        self._leagues = leagues

    def mail_leagues(self):
        return League.objects.filter(pk__in=[lg.pk for lg in self._leagues])


@pytest.mark.sweep
def test_remind_reviewers_without_a_league_means_the_callers_own_leagues():
    mine, theirs = LeagueFactory(), LeagueFactory()
    rule = {"reviews": {"leagues": [], "item": ""}}
    _limit_reviews(_View([mine]), rule)
    assert rule["reviews"]["leagues"] == [mine.pk]
    rule = {"reviews": {"leagues": [theirs.pk], "item": ""}}
    _limit_reviews(_View([mine]), rule)
    assert rule["reviews"]["leagues"] == []
