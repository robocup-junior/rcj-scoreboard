"""Tests for the Single Elim fixture generator (#23)."""

import pytest

from core.tests.factories import StageEntryFactory, StageFactory
from soccer.fixtures import FixtureGenerationError, generate_single_elim
from soccer.fixtures.single_elim import _round_labels
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory


@pytest.mark.django_db
class TestSingleElimGuards:
    def test_refuses_non_se_stage(self):
        stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage)
        with pytest.raises(FixtureGenerationError, match="not a single-elim"):
            generate_single_elim(stage)

    def test_refuses_missing_config(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        # No SoccerStageConfigFactory call — config missing.
        with pytest.raises(FixtureGenerationError, match="no SoccerStageConfig"):
            generate_single_elim(stage)

    def test_refuses_se_bracket_size_unset(self):
        """Raw .update() forces se_bracket_size=None on an SE config row
        (setting rr_legs=2 keeps the exactly_one_type_field CheckConstraint
        happy). Only SoccerStageConfig.clean() normally rejects this;
        the fixture guard is the last line of defence."""
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        config = SoccerStageConfigFactory(stage=stage)
        type(config).objects.filter(pk=config.pk).update(se_bracket_size=None, rr_legs=2)
        stage = type(stage).objects.get(pk=stage.pk)
        with pytest.raises(FixtureGenerationError, match="no se_bracket_size"):
            generate_single_elim(stage)

    def test_refuses_existing_matches(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        StageEntryFactory(stage=stage, seed=1)
        StageEntryFactory(stage=stage, seed=2)
        MatchFactory(stage=stage, sequence=99)
        with pytest.raises(FixtureGenerationError, match="already has"):
            generate_single_elim(stage)

    def test_refuses_zero_teams(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        with pytest.raises(FixtureGenerationError, match="no active StageEntry"):
            generate_single_elim(stage)

    def test_refuses_one_team(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        StageEntryFactory(stage=stage, seed=1)
        with pytest.raises(FixtureGenerationError, match="at least 2 teams"):
            generate_single_elim(stage)

    def test_refuses_teams_exceeding_bracket(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        for i in range(5):
            StageEntryFactory(stage=stage, seed=i + 1)
        with pytest.raises(FixtureGenerationError, match=r"5 teams.*bracket.*4"):
            generate_single_elim(stage)


class TestRoundLabels:
    """Pure helper — maps round-entering team count → per-match labels.

    The suffix after the colon in ``R{N}:{i}`` matches the textbook
    abbreviation for named rounds: ``F`` (size 2), ``SF{1..2}`` (size 4),
    ``QF{1..4}`` (size 8), ``R{N}:{i}`` for sizes 16+.
    """

    def test_size_2_returns_final(self):
        assert _round_labels(round_size=2) == ["F"]

    def test_size_4_returns_two_semis(self):
        assert _round_labels(round_size=4) == ["SF1", "SF2"]

    def test_size_8_returns_four_quarters(self):
        assert _round_labels(round_size=8) == ["QF1", "QF2", "QF3", "QF4"]

    def test_size_16_uses_sized_labels(self):
        assert _round_labels(round_size=16) == [f"R16:{i}" for i in range(1, 9)]

    def test_size_32_uses_sized_labels(self):
        assert _round_labels(round_size=32) == [f"R32:{i}" for i in range(1, 17)]
