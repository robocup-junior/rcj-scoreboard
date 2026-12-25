"""Helpers shared between tests, moved out of ``test_standings_views``."""

from django.utils import timezone

from core.tests.factories import StageEntryFactory, TeamFactory, UserFactory
from soccer.models import Match
from soccer.tests.factories import MatchFactory
from tests.helpers import url


def completed(stage, home, away, home_goals, away_goals, **kwargs):
    return MatchFactory(
        stage=stage,
        home_team=home,
        away_team=away,
        status=Match.Status.COMPLETED,
        home_goals=home_goals,
        away_goals=away_goals,
        reported_by=UserFactory(),
        reported_at=timezone.now(),
        **kwargs,
    )


def entered_teams(stage, *names, group=None):
    teams = [TeamFactory(league=stage.league, name=name) for name in names]
    for team in teams:
        StageEntryFactory(stage=stage, team=team, group=group)
    return teams


def leaf_url(league):
    return url("soccer:league_standings", league)
