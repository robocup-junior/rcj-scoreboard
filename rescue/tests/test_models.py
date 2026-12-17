"""Tests for rescue models: stage-scoped Round/Map, tournament-scoped Field,
and RescueRun's cross-model validation."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError

from core.models import Stage
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, TournamentFactory
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_LINE, RESCUE_STAGE_TYPE_MAZE
from rescue.models import RescueMap, RescueRound, RescueRun
from rescue.tests.factories import (
    RescueFieldFactory,
    RescueMapFactory,
    RescueRoundFactory,
    RescueRunFactory,
)
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def _run_stage(tournament=None, stage_type=RESCUE_STAGE_TYPE_LINE):
    league = LeagueFactory(tournament=tournament) if tournament else LeagueFactory()
    return StageFactory(league=league, league_app=RESCUE_APP_LABEL, stage_type=stage_type)


class TestRescueRound:
    def test_unique_per_stage(self):
        stage = _run_stage()
        RescueRound.objects.create(stage=stage, name="R1")
        with pytest.raises(IntegrityError):
            RescueRound.objects.create(stage=stage, name="R1")

    def test_same_name_allowed_in_two_stages(self):
        tournament = TournamentFactory()
        RescueRound.objects.create(stage=_run_stage(tournament), name="R1")
        RescueRound.objects.create(stage=_run_stage(tournament, RESCUE_STAGE_TYPE_MAZE), name="R1")
        assert RescueRound.objects.filter(name="R1").count() == 2

    def test_rejects_non_run_stage(self):
        stage = StageFactory(league_app=RESCUE_APP_LABEL, stage_type="technical_challenge")
        with pytest.raises(ValidationError):
            RescueRound(stage=stage, name="R1").full_clean()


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
    def test_matches_and_runs_share_the_counter(self, tournament, stage):
        first = MatchFactory(stage=stage)
        run = RescueRunFactory(stage=_run_stage(tournament))
        run.score = 10
        run.save()
        run.refresh_from_db()
        assert (first.number, run.number) == (1, 2)
        run.delete()
        assert MatchFactory(stage=stage).number == 3

    def test_codes_count_each_stage_separately_and_outlive_a_schedule_reset(self, tournament):
        league = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
        stages = [
            StageFactory(league=league, league_app="rescue", stage_type="line", order=i)
            for i in (1, 2)
        ]
        first = RescueRunFactory(stage=stages[0])
        assert first.reference == "1 · RL#1:01"
        first.delete()
        assert RescueRunFactory(stage=stages[1]).code == "RL#2:01"
        assert RescueRunFactory(stage=stages[0]).code == "RL#1:02"

    @pytest.mark.audit_unlogged("test data: the reorder view logs its own updates")
    def test_a_reordered_stage_skips_codes_another_stage_printed(self, tournament):
        league = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
        first, second = (
            StageFactory(league=league, league_app="rescue", stage_type="line", order=i)
            for i in (1, 2)
        )
        printed = RescueRunFactory(stage=first)
        # What StageReorderView does: the second stage moves to the front.
        Stage.objects.filter(pk=first.pk).update(order=3)
        Stage.objects.filter(pk=second.pk).update(order=1)
        second.refresh_from_db()
        moved = RescueRunFactory(stage=second)
        assert (printed.code, moved.code) == ("RL#1:01", "RL#1:02")
        assert RescueRunFactory(stage=second).code == "RL#1:03"

    def test_a_manual_match_number_cannot_claim_a_run(self, tournament, stage):
        run = RescueRunFactory(stage=_run_stage(tournament))
        with pytest.raises(ValidationError) as caught:
            MatchFactory(stage=stage, number=run.number)
        assert "number" in caught.value.message_dict

    @pytest.mark.parametrize("shared", ["code", "number"])
    def test_the_database_refuses_a_repeat_in_the_tournament(self, shared):
        taken = RescueRunFactory(stage=_run_stage())
        other = _run_stage(taken.stage.league.tournament)
        row = RescueRunFactory.build(stage=other, field=taken.field)
        row.tournament_id, row.number, row.code = taken.tournament_id, 999, "RL#9:99"
        setattr(row, shared, getattr(taken, shared))
        # bulk_create skips save() and its code assignment: only the database stands in the way.
        with pytest.raises(IntegrityError):
            RescueRun.objects.bulk_create([row])

    def test_a_code_skips_one_a_soccer_match_holds(self, tournament, stage):
        run_stage = _run_stage(tournament)
        code = f"{run_stage.league.abbrev}#{run_stage.order}:01"
        MatchFactory(stage=stage, code=code)  # typed by hand, or left by an admin rename
        assert RescueRunFactory(stage=run_stage).code.endswith(":02")

    def test_a_match_cannot_take_the_code_of_a_run_printed_under_an_old_league_code(
        self, tournament
    ):
        rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
        RescueRunFactory(
            stage=StageFactory(league=rescue, league_app="rescue", stage_type="line", order=1)
        )
        # The admin renames the Rescue league; its run keeps the code it was printed with.
        rescue.abbrev = "RX"
        rescue.save()
        soccer = StageFactory(league=LeagueFactory(tournament=tournament, abbrev="RL"), order=1)
        with pytest.raises(ValidationError) as caught:
            MatchFactory(stage=soccer, sequence=1)
        assert caught.value.message_dict["code"] == [
            "Match code 'RL#1:01' is held by a Rescue run of this tournament."
        ]

    def test_round_must_belong_to_the_runs_stage(self):
        stage = _run_stage()
        other_round = RescueRoundFactory(stage=_run_stage(stage.league.tournament))
        field = RescueFieldFactory(tournament=stage.league.tournament)
        map_ = RescueMapFactory(stage=stage)
        run = RescueRun(stage=stage, round=other_round, field=field, map=map_)
        with pytest.raises(ValidationError, match="run's stage"):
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

    def test_time_display_formats_mmss(self):
        run = RescueRun(time_seconds=125)
        assert run.time_display == "02:05"
