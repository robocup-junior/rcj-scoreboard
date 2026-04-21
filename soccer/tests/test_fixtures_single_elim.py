"""Tests for the Single Elim fixture generator (#23)."""

import pytest

from core.tests.factories import StageEntryFactory, StageFactory
from soccer.fixtures import FixtureGenerationError, generate_single_elim
from soccer.fixtures.single_elim import MatchSpec, _bracket_plan, _round_labels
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


class TestBracketPlanFull:
    """Full brackets (T == B). Covers B=2, B=4, B=8, B=16; bronze on/off.

    ``_bracket_plan`` is pure: inputs are ints ``t``, ``bracket_size``,
    ``has_bronze``; output is an ordered list of MatchSpec tuples.
    Seeds use 1-based indices; None means "virtual" (covered in
    TestBracketPlanVirtual).
    """

    def test_b2_no_bronze(self):
        plan = _bracket_plan(t=2, bracket_size=2, has_bronze=False)
        assert plan == [
            MatchSpec(
                sequence=1,
                label="F",
                home_seed=1,
                away_seed=2,
                home_placeholder="",
                away_placeholder="",
            ),
        ]

    def test_b2_bronze_flag_ignored(self):
        # B=2 has no semis, so bronze is silently skipped.
        plan = _bracket_plan(t=2, bracket_size=2, has_bronze=True)
        assert [m.label for m in plan] == ["F"]

    def test_b4_no_bronze(self):
        plan = _bracket_plan(t=4, bracket_size=4, has_bronze=False)
        assert [m.label for m in plan] == ["SF1", "SF2", "F"]
        # SF1: seed 1 vs seed 4 (upper seed home)
        assert plan[0].home_seed == 1 and plan[0].away_seed == 4
        # SF2: seed 2 vs seed 3
        assert plan[1].home_seed == 2 and plan[1].away_seed == 3
        # Final: placeholders, no teams
        assert plan[2].home_seed is None and plan[2].away_seed is None
        assert plan[2].home_placeholder.endswith("SF1")
        assert plan[2].away_placeholder.endswith("SF2")
        assert plan[2].home_placeholder.startswith("Winner of ")

    def test_b4_with_bronze(self):
        plan = _bracket_plan(t=4, bracket_size=4, has_bronze=True)
        assert [m.label for m in plan] == ["SF1", "SF2", "F", "3RD"]
        bronze = plan[-1]
        assert bronze.home_seed is None and bronze.away_seed is None
        assert bronze.home_placeholder.startswith("Runner-up of ")
        assert bronze.home_placeholder.endswith("SF1")
        assert bronze.away_placeholder.endswith("SF2")

    def test_b8_with_bronze(self):
        plan = _bracket_plan(t=8, bracket_size=8, has_bronze=True)
        assert [m.label for m in plan] == [
            "QF1",
            "QF2",
            "QF3",
            "QF4",
            "SF1",
            "SF2",
            "F",
            "3RD",
        ]
        # Standard seeded bracket (recursive expansion): pairs in walk
        # order are (1,8), (4,5), (2,7), (3,6). Upper half (QF1, QF2)
        # feeds SF1; lower half (QF3, QF4) feeds SF2. This is
        # functionally equivalent to other visual bracket conventions
        # (same tournament outcome); the pair-order choice is
        # cosmetic and pinned by the algorithm in §3 of the design
        # doc.
        assert (plan[0].home_seed, plan[0].away_seed) == (1, 8)
        assert (plan[1].home_seed, plan[1].away_seed) == (4, 5)
        assert (plan[2].home_seed, plan[2].away_seed) == (2, 7)
        assert (plan[3].home_seed, plan[3].away_seed) == (3, 6)
        # SF1 fed by QF1 and QF2; SF2 fed by QF3 and QF4.
        assert plan[4].home_placeholder.endswith("QF1")
        assert plan[4].away_placeholder.endswith("QF2")
        assert plan[5].home_placeholder.endswith("QF3")
        assert plan[5].away_placeholder.endswith("QF4")

    def test_b8_pair_seeds_form_complete_bracket(self):
        """Property check: every seed 1..B appears exactly once in R1
        pairs, and each pair sums to B+1 (mirror seeding)."""
        plan = _bracket_plan(t=8, bracket_size=8, has_bronze=False)
        r1_pairs = [(m.home_seed, m.away_seed) for m in plan if m.label.startswith("QF")]
        seeds = sorted([s for pair in r1_pairs for s in pair])
        assert seeds == list(range(1, 9))
        for home, away in r1_pairs:
            assert home + away == 9

    def test_b16_no_bronze(self):
        plan = _bracket_plan(t=16, bracket_size=16, has_bronze=False)
        labels = [m.label for m in plan]
        assert labels[:8] == [f"R16:{i}" for i in range(1, 9)]
        assert labels[8:12] == ["QF1", "QF2", "QF3", "QF4"]
        assert labels[12:14] == ["SF1", "SF2"]
        assert labels[14] == "F"
        assert len(labels) == 15

    def test_b16_seeding_is_standard(self):
        plan = _bracket_plan(t=16, bracket_size=16, has_bronze=False)
        # Recursive-expansion bracket for B=16:
        # upper half feeds SF1 via QF1/QF2; lower feeds SF2 via QF3/QF4.
        # Concrete R1 walk below.
        r16_pairs = [(m.home_seed, m.away_seed) for m in plan[:8]]
        assert r16_pairs == [
            (1, 16),
            (8, 9),
            (4, 13),
            (5, 12),
            (2, 15),
            (7, 10),
            (3, 14),
            (6, 11),
        ]

    def test_b16_r1_is_complete_mirror_seeding(self):
        """Property check for B=16: every seed 1..16 appears once in
        R1, and each pair sums to 17."""
        plan = _bracket_plan(t=16, bracket_size=16, has_bronze=False)
        r1_pairs = [(m.home_seed, m.away_seed) for m in plan[:8]]
        seeds = sorted([s for pair in r1_pairs for s in pair])
        assert seeds == list(range(1, 17))
        for home, away in r1_pairs:
            assert home + away == 17
