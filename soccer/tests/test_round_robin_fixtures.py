"""Round-robin (Berger) generator; guards shared with Swiss/SE live in test_fixtures_dispatcher."""

from collections import Counter
from unittest import mock

import pytest
from auditlog.models import LogEntry

from core.models import StageEntry
from core.tests.factories import StageEntryFactory, UserFactory
from soccer.fixtures import round_robin as rr
from soccer.fixtures.common import FixtureGenerationError
from soccer.fixtures.generate import generate_fixtures
from soccer.fixtures.round_robin import _berger_pairings_for_group
from soccer.models import Match
from soccer.tests.factories import make_soccer_stage
from tests.facets import run_facets

pytestmark = pytest.mark.sweep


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


def _home_away_skew(pairs):
    home = Counter(h for _, h, _ in pairs)
    away = Counter(a for _, _, a in pairs)
    return max(abs(home[t] - away[t]) for t in home | away)


class TestBergerPairings:
    @pytest.mark.sweep
    @pytest.mark.parametrize("rr_legs", [1, 2])
    def test_single_entry_has_no_pairings(self, rr_legs):
        assert _berger(1, rr_legs) == []

    @pytest.mark.sweep
    def test_n4_exact_oracle(self):
        """Pins the shipped orientation rule, which the invariants alone would not."""
        assert _berger(4) == [(0, 1, 4), (0, 3, 2), (1, 3, 1), (1, 2, 4), (2, 1, 2), (2, 4, 3)]

    @pytest.mark.sweep
    def test_n5_exact_oracle(self):
        """Odd n: round 0 matches the old layout (top seed sits out), then the bye rotates."""
        assert _berger(5) == [
            (0, 5, 2),
            (0, 3, 4),
            (1, 4, 1),
            (1, 2, 3),
            (2, 3, 5),
            (2, 1, 2),
            (3, 2, 4),
            (3, 5, 1),
            (4, 1, 3),
            (4, 4, 5),
        ]

    @pytest.mark.sweep
    @pytest.mark.parametrize("n", [2, 3, 4, 5, 8, 11])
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
    @pytest.mark.sweep
    @pytest.mark.parametrize("n", [3, 4, 6, 9, 12])
    def test_home_away_balance(self, n):
        """Odd n plays an even n - 1 games each, so exact balance is reachable."""
        assert _home_away_skew(_berger(n)) <= (1 if n % 2 == 0 else 0)

    @pytest.mark.sweep
    @pytest.mark.parametrize("n", [3, 5, 11])
    @pytest.mark.parametrize("rr_legs", [1, 2])
    def test_odd_n_every_team_alternates_home_and_away_within_each_leg(self, n, rr_legs):
        """The mirror leg repeats one side at the leg boundary, so each leg is checked alone."""
        pairs = _berger(n, rr_legs)
        leg_size = len(pairs) // rr_legs
        for leg in range(rr_legs):
            fields = {}
            for _, home, away in pairs[leg * leg_size : (leg + 1) * leg_size]:
                fields.setdefault(home, []).append("H")
                fields.setdefault(away, []).append("A")
            assert all("HH" not in "".join(v) and "AA" not in "".join(v) for v in fields.values())


def facet_refuses_stage_without_entries():
    stage, _ = make_soccer_stage()
    with pytest.raises(FixtureGenerationError, match="no StageEntry rows"):
        generate_fixtures(stage)


def facet_refuses_group_without_active_entries():
    stage, _ = make_soccer_stage()
    StageEntryFactory(stage=stage, group=1, status=StageEntry.Status.WITHDRAWN)
    StageEntryFactory(stage=stage, group=2)
    with pytest.raises(FixtureGenerationError, match="group 1 has no active"):
        generate_fixtures(stage)


def facet_persists_scheduled_matches_in_sequence_with_codes():
    stage, _ = make_soccer_stage(entries=4)
    matches = generate_fixtures(stage)
    assert [m.sequence for m in matches] == list(range(1, 7))
    assert list(Match.objects.filter(stage=stage).order_by("sequence")) == matches
    assert all(m.pk is not None for m in matches)
    assert len({frozenset({m.home_team_id, m.away_team_id}) for m in matches}) == 6
    for m in matches:
        assert m.code.startswith(f"{stage.league.abbrev}#{stage.order}:")
        assert m.status == Match.Status.SCHEDULED
        assert not m.is_bye
        assert m.group is None


def facet_double_leg_two_teams_swap_home_and_away():
    stage, _ = make_soccer_stage(entries=2, rr_legs=2)
    first, second = generate_fixtures(stage)
    assert (first.home_team_id, first.away_team_id) == (
        second.away_team_id,
        second.home_team_id,
    )
    assert first.code != second.code


def facet_groups_interleave_round_first_and_copy_the_group():
    """Group 1 (n=4, 3 rounds) and group 2 (n=6, 5 rounds) alternate per round."""
    stage, _ = make_soccer_stage()
    for group, size in ((7, 4), (9, 6)):
        for seed in range(1, size + 1):
            StageEntryFactory(stage=stage, group=group, seed=seed)
    matches = generate_fixtures(stage)
    assert [m.group for m in matches] == [7, 7, 9, 9, 9] * 3 + [9, 9, 9] * 2


def facet_single_entry_refuses_without_freezing():
    stage, (entry,) = make_soccer_stage(entries=1)
    with pytest.raises(FixtureGenerationError, match="at least 2 active teams"):
        generate_fixtures(stage)
    assert not Match.objects.filter(stage=stage).exists()
    entry.refresh_from_db()
    assert entry.frozen_at is None


def facet_only_solo_groups_refuses_without_freezing():
    stage, _ = make_soccer_stage()
    StageEntryFactory(stage=stage, group=1)
    StageEntryFactory(stage=stage, group=2)
    with pytest.raises(FixtureGenerationError, match="at least 2 active teams"):
        generate_fixtures(stage)
    assert not Match.objects.filter(stage=stage).exists()
    assert not stage.entries.filter(frozen_at__isnull=False).exists()


def facet_solo_group_beside_a_playable_group_warns_and_freezes():
    stage, _ = make_soccer_stage()
    for group in (1, 1, 2):
        StageEntryFactory(stage=stage, group=group)
    # Mock the logger so the check does not depend on log propagation.
    with mock.patch.object(rr.logger, "warning") as warning:
        [match] = generate_fixtures(stage)
    assert match.group == 1
    assert "only 1 active entry" in warning.call_args.args[0]
    assert not stage.entries.filter(frozen_at__isnull=True).exists()


def facet_mid_save_failure_rolls_back_matches_and_freeze():
    stage, _ = make_soccer_stage(entries=4)
    real_save = Match.save
    calls = []

    def flaky_save(self, *args, **kwargs):
        calls.append(self)
        if len(calls) == 3:
            raise RuntimeError("simulated mid-save failure")
        return real_save(self, *args, **kwargs)

    with mock.patch.object(Match, "save", flaky_save), pytest.raises(RuntimeError):
        generate_fixtures(stage)
    assert not Match.objects.filter(stage=stage).exists()
    assert not stage.entries.filter(frozen_at__isnull=False).exists()


def facet_create_log_entry_records_fixture_fields():
    stage, _ = make_soccer_stage(entries=2)
    [match] = generate_fixtures(stage, actor=UserFactory())
    changes = LogEntry.objects.get_for_object(match).get().changes_dict
    assert changes["stage"][1] == str(stage.pk)
    assert changes["sequence"][1] == str(match.sequence)
    assert changes["home_team"][1] == str(match.home_team_id)
    assert changes["away_team"][1] == str(match.away_team_id)
    assert changes["status"][1] == Match.Status.SCHEDULED
    assert changes["is_bye"][1] == "False"


@pytest.mark.django_db
def test_round_robin_generation():
    """Round-robin generation and its refusals: one stage per facet, each rolled back (run_facets)."""
    run_facets(
        locals(),
        facet_refuses_stage_without_entries,
        facet_refuses_group_without_active_entries,
        facet_persists_scheduled_matches_in_sequence_with_codes,
        facet_double_leg_two_teams_swap_home_and_away,
        facet_groups_interleave_round_first_and_copy_the_group,
        facet_single_entry_refuses_without_freezing,
        facet_only_solo_groups_refuses_without_freezing,
        facet_solo_group_beside_a_playable_group_warns_and_freezes,
        facet_mid_save_failure_rolls_back_matches_and_freeze,
        facet_create_log_entry_records_fixture_fields,
    )
