"""Tests for the round-robin fixture generator (#20)."""

import pytest
from django.core.exceptions import ValidationError

from core.models import StageEntry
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
        withdrawn.status = StageEntry.Status.WITHDRAWN
        withdrawn.save()
        StageEntryFactory(stage=stage, group=2)
        with pytest.raises(FixtureGenerationError, match="group 1 has no active"):
            generate_round_robin(stage)

    def test_refuses_rr_legs_unset(self):
        """Round-trip through raw .update() to produce an RR stage whose
        config row has ``rr_legs=None`` (with ``swiss_rounds=3`` instead,
        to keep the ``exactly_one_type_field`` CheckConstraint happy).
        This is the mismatched state that only ``SoccerStageConfig.clean()``
        normally rejects — the fixture guard is the last line of defence."""
        stage = StageFactory()
        config = SoccerStageConfigFactory(stage=stage)
        type(config).objects.filter(pk=config.pk).update(
            rr_legs=None,
            swiss_rounds=3,
        )
        # Re-fetch to bust the cached OneToOneField reverse accessor so
        # _assert_rr_config reads the post-.update() DB state.
        stage = type(stage).objects.get(pk=stage.pk)
        with pytest.raises(FixtureGenerationError, match="no rr_legs"):
            generate_round_robin(stage)

    def test_fixture_generation_error_is_validation_error(self):
        # Paper-trail for the subclass invariant — callers can catch
        # ValidationError and cover both admin-form and generator paths.
        stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage)
        with pytest.raises(ValidationError):
            generate_round_robin(stage)
