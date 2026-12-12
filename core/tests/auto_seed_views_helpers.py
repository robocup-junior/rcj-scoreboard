"""Helpers shared between tests, moved out of ``test_auto_seed_views``."""

from django.utils import timezone

from core.tests.factories import StageEntryFactory, StageFactory, TeamFactory, UserFactory
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, Match
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory


def _source(league, names, results):
    """RR source (order 1) with ``names`` entered; ``results`` are (home, away, hg, ag) indexes."""
    source = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN, league=league, order=1)
    SoccerStageConfigFactory(stage=source, rr_legs=1)
    teams = [
        TeamFactory(league=league, name=name, start_number=i + 1) for i, name in enumerate(names)
    ]
    for team in teams:
        StageEntryFactory(stage=source, team=team)
    reporter = UserFactory()
    for home, away, home_goals, away_goals in results:
        MatchFactory(
            stage=source,
            home_team=teams[home],
            away_team=teams[away],
            status=Match.Status.COMPLETED,
            home_goals=home_goals,
            away_goals=away_goals,
            reported_by=reporter,
            reported_at=timezone.now(),
        )
    return source, teams


def _ranked_source(league, n):
    """T1 > T2 > ... : the lower index wins every pairing 1-0."""
    pairs = [(i, j, 1, 0) for i in range(n) for j in range(i + 1, n)]
    return _source(league, [f"T{i}" for i in range(1, n + 1)], pairs)


def _target(league, source, size=4):
    target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM, league=league, order=2)
    SoccerStageConfigFactory(stage=target, se_bracket_size=size, seed_source_stage=source)
    return target
