"""Fixtures shared by the soccer tests."""
from inspection.tests.factories import LeagueInspectionFactory, staff_client


# --- inspection fixtures (soccer inspection tests and the inspection app's soccer cases) -------


@pytest.fixture
def profile(league):
    """A soccer league inspected at one Infrared checklist, one robot per team."""
    return LeagueInspectionFactory(league=league, category="infrared", robots_per_team=1)


@pytest.fixture
def team(league):
    return TeamFactory(league=league)


@pytest.fixture
def media_root(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    return tmp_path


@pytest.fixture
def inspector_client(client, tournament):
    return staff_client(client, tournament, "soccer.inspector")


@pytest.fixture
def committee_client(client, tournament):
    return staff_client(client, tournament, "soccer.committee")

import pytest
from django.utils import timezone
from core.tests.factories import StageEntryFactory, StageFactory, TeamFactory, UserFactory
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, Match
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory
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