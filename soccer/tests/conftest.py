"""Fixtures shared by the soccer tests."""

import pytest
from django.utils import timezone

from core.tests.factories import StageEntryFactory, StageFactory, TeamFactory, UserFactory
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, Match
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory


@pytest.fixture
def advanceable(tournament, league):
    """``advanceable(n, size)`` -> target: RR source (order 1) of ``n`` teams, SE target (order 2).

    A complete source ranks Team1 > Team2 > ...; ``draws=True`` makes every match 1-1 so the
    start-number fallback decides the cut.
    """

    def make(n=4, size=4, complete=True, draws=False, target_type=STAGE_TYPE_SINGLE_ELIM, **config):
        source = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=1)
        target = StageFactory(league=league, stage_type=target_type, order=2)
        if target_type == STAGE_TYPE_SINGLE_ELIM:
            config = {"se_bracket_size": size, "third_place_match": False, **config}
        SoccerStageConfigFactory(stage=target, seed_source_stage=source, **config)
        teams = [
            TeamFactory(league=league, name=f"Team{i}", start_number=i) for i in range(1, n + 1)
        ]
        for team in teams:
            StageEntryFactory(stage=source, team=team)
        pairs = [(home, away) for i, home in enumerate(teams) for away in teams[i + 1 :]]
        for seq, (home, away) in enumerate(pairs, start=1):
            result = {}
            if complete:
                goals = (1, 1) if draws else (2, 0)
                result = {
                    "home_goals": goals[0],
                    "away_goals": goals[1],
                    "home_points": 1 if draws else 3,
                    "away_points": 1 if draws else 0,
                    "reported_by": UserFactory(),
                    "reported_at": timezone.now(),
                }
            MatchFactory(
                stage=source,
                group=1,
                sequence=seq,
                home_team=home,
                away_team=away,
                status=Match.Status.COMPLETED if complete else Match.Status.SCHEDULED,
                **result,
            )
        return target

    return make


@pytest.fixture
def places(monkeypatch):
    """Set the gameplay places the Overall graph reads: ``places({team.pk: place})``."""
    from documents.graphs import overall

    def set_places(by_team):
        monkeypatch.setattr(overall, "gameplay_places", lambda league: dict(by_team))

    return set_places


@pytest.fixture
def own_graph():
    """Save the league's own Soccer Overall graph, built from its parts now (so make its
    documents first): ``own_graph(league, maxima=..., scoring=...)`` as ``bundled.overall_graph``."""
    from documents.graphs import bundled, overall
    from documents.models import RankingSettings, ScoringGraph

    def save(league, **kwargs):
        graph = bundled.overall_graph("soccer", overall.parts_of(league), **kwargs)
        row = ScoringGraph.objects.create(
            tournament=league.tournament,
            kind=ScoringGraph.Kind.OVERALL,
            year=bundled.YEAR,
            name=f"{league.abbrev} Overall",
            definition=graph,
        )
        RankingSettings.objects.update_or_create(league=league, defaults={"scoring_graph": row})

    return save
