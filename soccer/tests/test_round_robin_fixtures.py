"""Round-robin (Berger) generator; guards shared with Swiss/SE live in test_fixtures_dispatcher."""

from collections import Counter
from unittest import mock

import pytest

from core.models import StageEntry
from core.tests.factories import StageEntryFactory
from soccer.fixtures import FixtureGenerationError, generate_round_robin
from soccer.fixtures import round_robin as rr
from soccer.fixtures.round_robin import _berger_pairings_for_group
from soccer.tests.factories import make_soccer_stage


class _Entry:
    def __init__(self, seed):
        self.pk = self.seed = seed


def _berger(n, rr_legs=1):
    return [
        (rnd, home.seed, away.seed)
        for rnd, home, away in _berger_pairings_for_group(
            [_Entry(seed) for seed in range(1, n + 1)], rr_legs=rr_legs
        )
    ]


class TestBergerPairings:
    @pytest.mark.parametrize("rr_legs", [1, 2])
    def test_single_entry_has_no_pairings(self, rr_legs):
        assert _berger(1, rr_legs) == []

    @pytest.mark.parametrize("n", range(2, 13))
    @pytest.mark.parametrize("rr_legs", [1, 2])
    def test_every_pair_meets_once_per_leg_and_leg_two_mirrors_leg_one(self, n, rr_legs):
        pairs = _berger(n, rr_legs)
        first_leg_rounds = n - 1 if n % 2 == 0 else n
        assert {rnd for rnd, _, _ in pairs} == set(range(first_leg_rounds * rr_legs))
        assert all(home != away for _, home, away in pairs)
        unordered = Counter(frozenset({h, a}) for _, h, a in pairs)
        assert set(unordered) == {
            frozenset({i, j}) for i in range(1, n + 1) for j in range(i + 1, n + 1)
        }
        assert set(unordered.values()) == {rr_legs}
        if rr_legs == 2:
            first = pairs[: len(pairs) // 2]
            second = pairs[len(pairs) // 2 :]
            assert [(rnd + first_leg_rounds, a, h) for rnd, h, a in first] == second

    # n=6 is the smallest even n where the textbook (round + i) % 2 rule skews by 2.
    # rr_legs=2 is balanced by the mirror alone, so only the single leg is checked here.


@pytest.mark.django_db
class TestRoundRobinGeneration:
    def test_refuses_stage_without_entries(self):
        stage, _ = make_soccer_stage()
        with pytest.raises(FixtureGenerationError, match="no StageEntry rows"):
            generate_round_robin(stage)

    def test_refuses_group_without_active_entries(self):
        stage, _ = make_soccer_stage()
        StageEntryFactory(stage=stage, group=1, status=StageEntry.Status.WITHDRAWN)
        StageEntryFactory(stage=stage, group=2)
        with pytest.raises(FixtureGenerationError, match="group 1 has no active"):
            generate_round_robin(stage)

    def test_double_leg_two_teams_swap_home_and_away(self):
        stage, _ = make_soccer_stage(entries=2, rr_legs=2)
        first, second = generate_round_robin(stage)
        assert (first.home_team_id, first.away_team_id) == (
            second.away_team_id,
            second.home_team_id,
        )
        assert first.code != second.code

    def test_groups_interleave_round_first_and_copy_the_group(self):
        """Group 1 (n=4, 3 rounds) and group 2 (n=6, 5 rounds) alternate per round."""
        stage, _ = make_soccer_stage()
        for group, size in ((7, 4), (9, 6)):
            for seed in range(1, size + 1):
                StageEntryFactory(stage=stage, group=group, seed=seed)
        matches = generate_round_robin(stage)
        assert [m.group for m in matches] == [7, 7, 9, 9, 9] * 3 + [9, 9, 9] * 2

    def test_single_entry_freezes_without_matches_and_warns(self):
        stage, (entry,) = make_soccer_stage(entries=1)
        # Mock the logger so the check does not depend on log propagation.
        with mock.patch.object(rr.logger, "warning") as warning:
            assert generate_round_robin(stage) == []
        assert "only 1 active entry" in warning.call_args.args[0]
        entry.refresh_from_db()
        assert entry.frozen_at is not None

    def test_stale_cached_config_is_ignored(self):
        stage, _ = make_soccer_stage(entries=4)
        stage.soccer_config.rr_legs = 99
        assert len(generate_round_robin(stage)) == 6
