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


# ---- pure helpers ----


class _FakeTeam:
    """Stand-in for a team with a pk, used in pure-function tests so
    the DFS pairer can be exercised without a DB round-trip."""

    def __init__(self, pk, name):
        self.pk = pk
        self.name = name

    def __repr__(self):
        return f"<_FakeTeam pk={self.pk} {self.name}>"


class TestDfsPair:
    def test_empty(self):
        from soccer.fixtures.swiss import _dfs_pair

        assert _dfs_pair([], set()) == []

    def test_two_teams_no_prior(self):
        from soccer.fixtures.swiss import _dfs_pair

        a = _FakeTeam(1, "A")
        b = _FakeTeam(2, "B")
        assert _dfs_pair([a, b], set()) == [(a, b)]

    def test_two_teams_already_played_returns_none(self):
        from soccer.fixtures.swiss import _dfs_pair

        a = _FakeTeam(1, "A")
        b = _FakeTeam(2, "B")
        played = {frozenset({1, 2})}
        assert _dfs_pair([a, b], played) is None

    def test_four_teams_nearest_rank_first(self):
        from soccer.fixtures.swiss import _dfs_pair

        t = [_FakeTeam(i + 1, f"T{i + 1}") for i in range(4)]
        # No prior matches — top team pairs with #2 (nearest rank).
        assert _dfs_pair(list(t), set()) == [(t[0], t[1]), (t[2], t[3])]

    def test_four_teams_backtracks_when_top_pair_played(self):
        """Top (rank 0) already played #2 (rank 1) → DFS tries rank 2
        → if that succeeds the remainder is (#2, #4)."""
        from soccer.fixtures.swiss import _dfs_pair

        t = [_FakeTeam(i + 1, f"T{i + 1}") for i in range(4)]
        played = {frozenset({1, 2})}
        assert _dfs_pair(list(t), played) == [(t[0], t[2]), (t[1], t[3])]

    def test_six_teams_all_rank0_opponents_blocked(self):
        """Rank 0 has played #2 and #3 → pairs with #4. Remaining:
        [#2, #3, #5, #6] → (#2,#3),(#5,#6) if those haven't played."""
        from soccer.fixtures.swiss import _dfs_pair

        t = [_FakeTeam(i + 1, f"T{i + 1}") for i in range(6)]
        played = {frozenset({1, 2}), frozenset({1, 3})}
        assert _dfs_pair(list(t), played) == [
            (t[0], t[3]),
            (t[1], t[2]),
            (t[4], t[5]),
        ]

    def test_no_rematch_free_solution_returns_none(self):
        """N=4: after 3 rounds every pair has played — the 4th round
        cannot be paired without rematches."""
        from soccer.fixtures.swiss import _dfs_pair

        t = [_FakeTeam(i + 1, f"T{i + 1}") for i in range(4)]
        played = {
            frozenset({1, 2}),
            frozenset({3, 4}),
            frozenset({1, 3}),
            frozenset({2, 4}),
            frozenset({1, 4}),
            frozenset({2, 3}),
        }
        assert _dfs_pair(list(t), played) is None


class TestSelectBye:
    def test_no_prior_byes_picks_lowest_rank(self):
        from soccer.fixtures.swiss import _select_bye

        t = [_FakeTeam(i + 1, f"T{i + 1}") for i in range(5)]
        # active_ranked is highest-rank-first (spec convention).
        # Lowest-ranked = last element.
        picked = _select_bye(t, prior_bye_team_ids=set())
        assert picked is t[-1]

    def test_skips_team_with_prior_bye(self):
        from soccer.fixtures.swiss import _select_bye

        t = [_FakeTeam(i + 1, f"T{i + 1}") for i in range(5)]
        picked = _select_bye(t, prior_bye_team_ids={t[-1].pk})
        assert picked is t[-2]

    def test_returns_none_when_all_had_byes(self):
        from soccer.fixtures.swiss import _select_bye

        t = [_FakeTeam(i + 1, f"T{i + 1}") for i in range(3)]
        picked = _select_bye(t, prior_bye_team_ids={x.pk for x in t})
        assert picked is None
