"""Tests for soccer.services.auto_seed (#25).

See docs/superpowers/specs/2026-04-22-auto-seed-from-source-design.md.
"""

import pytest

from core.tests.factories import StageFactory
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
)
from soccer.services import AutoSeedError, AutoSeedResult, AutoSeedTieAtCut
from soccer.services.auto_seed import auto_seed_from_source
from soccer.tests.factories import SoccerStageConfigFactory


def test_error_types_are_importable():
    assert issubclass(AutoSeedTieAtCut, AutoSeedError)
    assert AutoSeedResult.__dataclass_fields__.keys() == {"entries", "tied_at_cut"}


def test_service_function_is_importable():
    assert callable(auto_seed_from_source)


@pytest.mark.django_db
class TestTargetConfigPreflight:
    def test_refuses_non_se_target(self):
        """v1 supports SE targets only (spec §0, §7)."""
        target = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=target, rr_legs=1)
        with pytest.raises(AutoSeedError, match="single_elim"):
            auto_seed_from_source(target)

    def test_refuses_swiss_target(self):
        target = StageFactory(stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=target, swiss_rounds=3)
        with pytest.raises(AutoSeedError, match="single_elim"):
            auto_seed_from_source(target)

    def test_refuses_missing_soccer_config(self):
        target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        # No SoccerStageConfigFactory call.
        with pytest.raises(AutoSeedError, match="SoccerStageConfig"):
            auto_seed_from_source(target)

    def test_refuses_missing_seed_source_stage(self):
        target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        # seed_source_stage defaults to None on the factory.
        with pytest.raises(AutoSeedError, match="seed_source_stage"):
            auto_seed_from_source(target)
