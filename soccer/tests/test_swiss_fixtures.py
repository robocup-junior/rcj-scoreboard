"""Tests for the Swiss fixture generator (#22).

Mirrors the structure of ``test_round_robin_fixtures.py``.
"""

import pytest
from django.core.exceptions import ValidationError

from core.tests.factories import StageEntryFactory, StageFactory
from soccer.fixtures import FixtureGenerationError, generate_swiss_round
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SWISS,
)
from soccer.tests.factories import SoccerStageConfigFactory


def _swiss_stage(*, n, swiss_rounds=3):
    """Build a Swiss stage with ``n`` active entries seeded 1..n."""
    stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=swiss_rounds)
    entries = [StageEntryFactory(stage=stage, seed=i + 1) for i in range(n)]
    return stage, entries


@pytest.mark.django_db
class TestSwissGuards:
    def test_refuses_non_swiss_stage(self):
        stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        with pytest.raises(FixtureGenerationError, match="not a Swiss"):
            generate_swiss_round(stage)

    def test_refuses_missing_config(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
        # No SoccerStageConfigFactory call — config missing.
        with pytest.raises(FixtureGenerationError, match="no SoccerStageConfig"):
            generate_swiss_round(stage)

    def test_refuses_swiss_rounds_unset(self):
        """Round-trip through raw .update() to strip swiss_rounds while
        keeping the exactly-one-type-field CheckConstraint satisfied."""
        from soccer.models import SoccerStageConfig

        stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
        config = SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        SoccerStageConfig.objects.filter(pk=config.pk).update(
            swiss_rounds=None,
            rr_legs=1,
        )
        stage = type(stage).objects.get(pk=stage.pk)
        with pytest.raises(FixtureGenerationError, match="no swiss_rounds"):
            generate_swiss_round(stage)

    def test_refuses_n_lt_2(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        StageEntryFactory(stage=stage, seed=1)
        with pytest.raises(FixtureGenerationError, match="at least 2"):
            generate_swiss_round(stage)

    @pytest.mark.skip(reason="waiting on Task 6 persistence path")
    def test_refuses_when_at_max_rounds(self):
        """Already generated swiss_rounds rounds → refuse."""
        stage, _ = _swiss_stage(n=4, swiss_rounds=1)
        generate_swiss_round(stage)
        with pytest.raises(FixtureGenerationError, match="configured maximum"):
            generate_swiss_round(stage)

    @pytest.mark.skip(reason="waiting on Task 6 persistence path")
    def test_refuses_when_previous_round_incomplete(self):
        """Previous round has a SCHEDULED match → refuse."""
        stage, _ = _swiss_stage(n=4, swiss_rounds=3)
        generate_swiss_round(stage)
        with pytest.raises(FixtureGenerationError, match="unplayed match"):
            generate_swiss_round(stage)

    def test_fixture_generation_error_is_validation_error(self):
        stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        with pytest.raises(ValidationError):
            generate_swiss_round(stage)
