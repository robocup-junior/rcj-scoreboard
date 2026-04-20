"""Tests for the round-robin fixture generator (#20)."""

import pytest
from django.core.exceptions import ValidationError

from core.tests.factories import StageEntryFactory, StageFactory
from soccer.fixtures import FixtureGenerationError, generate_round_robin
from soccer.models import STAGE_TYPE_SWISS
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory


@pytest.mark.django_db
class TestRoundRobinGuards:
    def test_refuses_non_rr_stage(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage)
        with pytest.raises(FixtureGenerationError, match="not a round-robin"):
            generate_round_robin(stage)

    def test_refuses_missing_config(self):
        stage = StageFactory()
        # No SoccerStageConfigFactory call — config missing.
        with pytest.raises(FixtureGenerationError, match="no SoccerStageConfig"):
            generate_round_robin(stage)

    def test_refuses_existing_matches(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage)
        StageEntryFactory(stage=stage)
        StageEntryFactory(stage=stage)
        MatchFactory(stage=stage, sequence=99)
        with pytest.raises(FixtureGenerationError, match="already has"):
            generate_round_robin(stage)

    def test_refuses_empty_group(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage)
        # group=1 has one withdrawn entry (not active); group=2 has
        # one active entry. Guard fires on group=1.
        withdrawn = StageEntryFactory(stage=stage, group=1)
        withdrawn.status = "withdrawn"
        withdrawn.save()
        StageEntryFactory(stage=stage, group=2)
        with pytest.raises(FixtureGenerationError, match="group 1 has no active"):
            generate_round_robin(stage)

    def test_fixture_generation_error_is_validation_error(self):
        # Paper-trail for the subclass invariant — callers can catch
        # ValidationError and cover both admin-form and generator paths.
        stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage)
        with pytest.raises(ValidationError):
            generate_round_robin(stage)
