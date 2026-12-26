"""Tests for rescue models: stage-scoped Round/Map, tournament-scoped Field,
and RescueRun's cross-model validation."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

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


class TestRescueRun:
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
