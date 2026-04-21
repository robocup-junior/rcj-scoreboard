"""Tests for the Single Elim fixture generator (#23)."""

import pytest

from core.tests.factories import StageFactory
from soccer.fixtures import FixtureGenerationError, generate_single_elim
from soccer.models import STAGE_TYPE_ROUND_ROBIN
from soccer.tests.factories import SoccerStageConfigFactory


@pytest.mark.django_db
class TestSingleElimGuards:
    def test_refuses_non_se_stage(self):
        stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage)
        with pytest.raises(FixtureGenerationError, match="not a single-elim"):
            generate_single_elim(stage)
