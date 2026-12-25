"""Helpers shared between tests, moved out of ``test_auto_seed``."""

from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, SoccerStageConfig
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory, report_match
from tests.helpers import change


def _link(target, source):
    change(SoccerStageConfig.objects.get(stage=target), seed_source_stage=source)


def _target(source, size=4, *, league=None, order=None, **config):
    target = StageFactory(
        stage_type=STAGE_TYPE_SINGLE_ELIM,
        league=league or source.league,
        order=source.order + 1 if order is None else order,
    )
    SoccerStageConfigFactory(stage=target, se_bracket_size=size, **config)
    _link(target, source)
    return target


def _source(n_teams, *, cycle=False):
    """RR source where team i beats team j (i < j) 1:0; ``cycle`` makes A>B>C>A instead."""
    league = LeagueFactory()
    source = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN, league=league, order=1)
    SoccerStageConfigFactory(stage=source, rr_legs=1)
    names = "ABC" if cycle else [f"T{i}" for i in range(1, n_teams + 1)]
    teams = [TeamFactory(league=league, name=name, start_number=i) for i, name in enumerate(names)]
    for team in teams:
        StageEntryFactory(stage=source, team=team)
    if cycle:
        pairs = [(teams[0], teams[1]), (teams[1], teams[2]), (teams[2], teams[0])]
    else:
        pairs = [(home, away) for i, home in enumerate(teams) for away in teams[i + 1 :]]
    reporter = UserFactory()
    for home, away in pairs:
        match = MatchFactory(stage=source, home_team=home, away_team=away)
        report_match(match, 1, 0, reporter=reporter)
    return source, teams
