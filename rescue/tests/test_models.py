"""Tests for rescue models: stage-scoped Round/Map, tournament-scoped Field,
and RescueRun's cross-model validation."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.models import Stage
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory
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


def _run_stage(tournament, stage_type=RESCUE_STAGE_TYPE_LINE):
    return StageFactory(
        league=LeagueFactory(tournament=tournament),
        league_app=RESCUE_APP_LABEL,
        stage_type=stage_type,
    )


class TestRescueRoundAndMap:
    def test_each_is_unique_per_stage_but_not_across_stages_and_needs_a_run_stage(self, tournament):
        stage = _run_stage(tournament)
        for model, name in ((RescueRound, "R1"), (RescueMap, "M1")):
            model.objects.create(stage=stage, name=name)
            with pytest.raises(IntegrityError), transaction.atomic():
                model.objects.create(stage=stage, name=name)
            other = _run_stage(tournament, RESCUE_STAGE_TYPE_MAZE)
            model.objects.create(stage=other, name=name)  # the same name in another stage is fine
            assert model.objects.filter(name=name).count() == 2

        challenge = StageFactory(league_app=RESCUE_APP_LABEL, stage_type="technical_challenge")
        for row in (RescueRound(stage=challenge, name="R2"), RescueMap(stage=challenge, name="M2")):
            with pytest.raises(ValidationError):
                row.full_clean()

    @pytest.mark.sweep
    def test_a_map_is_refused_on_a_simulation_stage(self):
        """Simulation is a run stage (RescueRun works there) but has no map
        concept at all -- source: models/simRun.js carries no map field."""
        stage = StageFactory(league_app=RESCUE_APP_LABEL, stage_type="simulation")
        with pytest.raises(ValidationError):
            RescueMap(stage=stage, name="M1").full_clean()


class TestRescueRun:
    @pytest.mark.sweep
    def test_matches_and_runs_share_the_counter(self, tournament, stage):
        first = MatchFactory(stage=stage)
        run = RescueRunFactory(stage=_run_stage(tournament))
        run.score = 10
        run.save()
        run.refresh_from_db()
        assert (first.number, run.number) == (1, 2)
        run.delete()
        assert MatchFactory(stage=stage).number == 3

    @pytest.mark.sweep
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

    @pytest.mark.sweep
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

    @pytest.mark.sweep
    def test_a_manual_match_number_cannot_claim_a_run(self, tournament, stage):
        run = RescueRunFactory(stage=_run_stage(tournament))
        with pytest.raises(ValidationError) as caught:
            MatchFactory(stage=stage, number=run.number)
        assert "number" in caught.value.message_dict

    @pytest.mark.sweep
    def test_the_database_refuses_a_repeat_in_the_tournament(self, tournament):
        taken = RescueRunFactory(stage=_run_stage(tournament))
        other = _run_stage(tournament)
        for shared in ("code", "number"):
            row = RescueRunFactory.build(stage=other, field=taken.field)
            row.tournament_id, row.number, row.code = taken.tournament_id, 999, "RL#9:99"
            setattr(row, shared, getattr(taken, shared))
            # bulk_create skips save() and its code assignment: only the database stands in the way.
            with pytest.raises(IntegrityError), transaction.atomic():
                RescueRun.objects.bulk_create([row])

    @pytest.mark.sweep
    def test_a_code_skips_one_a_soccer_match_holds(self, tournament, stage):
        run_stage = _run_stage(tournament)
        code = f"{run_stage.league.abbrev}#{run_stage.order}:01"
        MatchFactory(stage=stage, code=code)  # typed by hand, or left by an admin rename
        assert RescueRunFactory(stage=run_stage).code.endswith(":02")

    @pytest.mark.sweep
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

    def test_a_run_needs_its_round_field_map_and_team_from_its_own_stage_tournament_and_league(
        self, tournament
    ):
        stage = _run_stage(tournament)
        other_stage = _run_stage(tournament)
        field = RescueFieldFactory(tournament=tournament)
        map_ = RescueMapFactory(stage=stage)
        other_round = RescueRoundFactory(stage=other_stage)
        run = RescueRun(stage=stage, round=other_round, field=field, map=map_)
        with pytest.raises(ValidationError, match="run's stage"):
            run.full_clean(exclude=["field", "map"])
        run = RescueRun(stage=stage, field=RescueFieldFactory(), map=map_)  # another tournament
        with pytest.raises(ValidationError, match="tournament"):
            run.full_clean(exclude=["map"])
        run = RescueRun(stage=stage, field=field, map=RescueMapFactory(stage=other_stage))
        with pytest.raises(ValidationError, match="stage"):
            run.full_clean(exclude=["field"])
        run = RescueRun(stage=stage, field=field, map=map_, team=TeamFactory())  # another league
        with pytest.raises(ValidationError, match="league"):
            run.full_clean(exclude=["field", "map"])

    @pytest.mark.sweep
    def test_time_display_formats_mmss(self):
        run = RescueRun(time_seconds=125)
        assert run.time_display == "02:05"
