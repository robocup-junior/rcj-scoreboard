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
def match(stage):
    return MatchFactory(stage=stage)


@pytest.fixture
def places(monkeypatch):
    """Set the gameplay places the scoring graph reads: ``places({team.pk: place})``."""
    from soccer.results import stage_ranking

    def set_places(by_team):
        monkeypatch.setattr(stage_ranking, "gameplay_places", lambda league: dict(by_team))

    return set_places


@pytest.fixture
def edit_graph():
    """Change the league's own scoring graph (made now from the bundled one, so make its documents
    and interviews first): ``edit_graph(league, hand={"interview": 10}, places=("10, 5", "20"))``
    sets the typed-in scores' maxima and Table 1's listed points and base."""
    from documents.graphs.library import ensure_graph

    def edit(league, *, hand=None, places=None):
        row = ensure_graph(league)
        for node in row.definition["nodes"]:
            if node["type"] == "hand" and node["settings"]["key"] in (hand or {}):
                node["settings"]["max"] = str(hand[node["settings"]["key"]])
            if node["type"] == "places" and places:
                node["settings"]["top"], node["settings"]["base"] = places
        row.save()

    return edit
