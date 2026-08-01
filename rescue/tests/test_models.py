"""Tests for rescue models: tournament-scoped Round/Field, stage-scoped Map,
and RescueRun's cross-model validation."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError

from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, TournamentFactory
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_LINE, RESCUE_STAGE_TYPE_MAZE
from rescue.models import RescueField, RescueMap, RescueRound, RescueRun
from rescue.tests.factories import RescueFieldFactory, RescueMapFactory, RescueRoundFactory

pytestmark = pytest.mark.django_db


def _run_stage(tournament=None, stage_type=RESCUE_STAGE_TYPE_LINE):
    league = LeagueFactory(tournament=tournament) if tournament else LeagueFactory()
    return StageFactory(league=league, league_app=RESCUE_APP_LABEL, stage_type=stage_type)


class TestRescueRound:
    def test_unique_per_tournament(self):
        tournament = TournamentFactory()
        RescueRound.objects.create(tournament=tournament, name="R1")
        with pytest.raises(IntegrityError):
            RescueRound.objects.create(tournament=tournament, name="R1")

    def test_same_name_allowed_across_tournaments(self):
        RescueRound.objects.create(tournament=TournamentFactory(), name="R1")
        # Different tournament -> no collision.
        RescueRound.objects.create(tournament=TournamentFactory(), name="R1")
        assert RescueRound.objects.filter(name="R1").count() == 2

    def test_shared_across_leagues_in_same_tournament(self):
        """A round is not league-scoped: two leagues in the same tournament
        can both reference the same RescueRound row."""
        tournament = TournamentFactory()
        round_ = RescueRoundFactory(tournament=tournament)
        line_stage = _run_stage(tournament, RESCUE_STAGE_TYPE_LINE)
        maze_stage = _run_stage(tournament, RESCUE_STAGE_TYPE_MAZE)
        assert round_.tournament_id == line_stage.league.tournament_id
        assert round_.tournament_id == maze_stage.league.tournament_id


class TestRescueField:
    def test_unique_per_tournament(self):
        tournament = TournamentFactory()
        RescueField.objects.create(tournament=tournament, name="F1")
        with pytest.raises(IntegrityError):
            RescueField.objects.create(tournament=tournament, name="F1")


class TestRescueMap:
    def test_unique_per_stage(self):
        stage = _run_stage()
        RescueMap.objects.create(stage=stage, name="M1")
        with pytest.raises(IntegrityError):
            RescueMap.objects.create(stage=stage, name="M1")

    def test_rejects_non_run_stage(self):
        stage = StageFactory(league_app=RESCUE_APP_LABEL, stage_type="technical_challenge")
        map_ = RescueMap(stage=stage, name="M1")
        with pytest.raises(ValidationError):
            map_.full_clean()

    def test_rejects_simulation_stage(self):
        """Simulation is a run stage (RescueRun works there) but has no map
        concept at all -- source: models/simRun.js carries no map field."""
        stage = StageFactory(league_app=RESCUE_APP_LABEL, stage_type="simulation")
        map_ = RescueMap(stage=stage, name="M1")
        with pytest.raises(ValidationError):
            map_.full_clean()

    def test_same_name_allowed_across_different_stages(self):
        stage_a = _run_stage()
        stage_b = _run_stage()
        RescueMap.objects.create(stage=stage_a, name="M1")
        RescueMap.objects.create(stage=stage_b, name="M1")
        assert RescueMap.objects.filter(name="M1").count() == 2


class TestRescueRun:
    def test_round_must_belong_to_stage_tournament(self):
        stage = _run_stage()
        other_round = RescueRoundFactory()  # different tournament
        field = RescueFieldFactory(tournament=stage.league.tournament)
        map_ = RescueMapFactory(stage=stage)
        run = RescueRun(stage=stage, round=other_round, field=field, map=map_)
        with pytest.raises(ValidationError, match="tournament"):
            run.full_clean(exclude=["field", "map"])

    def test_field_must_belong_to_stage_tournament(self):
        stage = _run_stage()
        other_field = RescueFieldFactory()  # different tournament
        map_ = RescueMapFactory(stage=stage)
        run = RescueRun(stage=stage, field=other_field, map=map_)
        with pytest.raises(ValidationError, match="tournament"):
            run.full_clean(exclude=["map"])

    def test_map_must_belong_to_same_stage(self):
        stage = _run_stage()
        other_stage = _run_stage(stage.league.tournament)
        field = RescueFieldFactory(tournament=stage.league.tournament)
        other_map = RescueMapFactory(stage=other_stage)
        run = RescueRun(stage=stage, field=field, map=other_map)
        with pytest.raises(ValidationError, match="stage"):
            run.full_clean(exclude=["field"])

    def test_team_must_belong_to_stage_league(self):
        stage = _run_stage()
        field = RescueFieldFactory(tournament=stage.league.tournament)
        map_ = RescueMapFactory(stage=stage)
        other_team = TeamFactory()  # different league
        run = RescueRun(stage=stage, field=field, map=map_, team=other_team)
        with pytest.raises(ValidationError, match="league"):
            run.full_clean(exclude=["field", "map"])

    def test_valid_run_saves(self):
        stage = _run_stage()
        field = RescueFieldFactory(tournament=stage.league.tournament)
        map_ = RescueMapFactory(stage=stage)
        round_ = RescueRoundFactory(tournament=stage.league.tournament)
        team = TeamFactory(league=stage.league)
        run = RescueRun(stage=stage, field=field, map=map_, round=round_, team=team)
        run.full_clean()
        run.save()
        assert run.pk is not None

    def test_time_display_formats_mmss(self):
        run = RescueRun(time_seconds=125)
        assert run.time_display == "02:05"
