"""Tests for the round-robin fixture generator (#20)."""

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from core.models import StageEntry
from core.tests.factories import StageEntryFactory, StageFactory
from soccer.fixtures import FixtureGenerationError, generate_round_robin
from soccer.fixtures.round_robin import _berger_pairings_for_group
from soccer.models import STAGE_TYPE_SWISS, Match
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


@pytest.mark.django_db
class TestBergerPairings:
    def _entries(self, n):
        """Return n active StageEntry rows with seeds 1..n."""
        stage = StageFactory()
        return [StageEntryFactory(stage=stage, seed=i + 1) for i in range(n)]

    def test_n_eq_1_returns_empty(self):
        entries = self._entries(1)
        assert _berger_pairings_for_group(entries, rr_legs=1) == []
        assert _berger_pairings_for_group(entries, rr_legs=2) == []

    def test_n_eq_2_legs_1_single_match(self):
        entries = self._entries(2)
        pairs = _berger_pairings_for_group(entries, rr_legs=1)
        assert len(pairs) == 1
        rnd, home, away = pairs[0]
        assert rnd == 0
        assert {home.pk, away.pk} == {entries[0].pk, entries[1].pk}

    def test_n_eq_2_legs_2_mirror_swaps_home_away(self):
        entries = self._entries(2)
        pairs = _berger_pairings_for_group(entries, rr_legs=2)
        assert len(pairs) == 2
        (r0, h0, a0), (r1, h1, a1) = pairs
        assert (r0, r1) == (0, 1)
        assert (h0.pk, a0.pk) == (a1.pk, h1.pk)  # mirror

    def test_even_n_every_pair_plays_once(self):
        entries = self._entries(4)
        pairs = _berger_pairings_for_group(entries, rr_legs=1)
        # 4 teams x (4-1) rounds x 4/2 matches = 6
        assert len(pairs) == 6
        # Round count
        rounds = {rnd for rnd, *_ in pairs}
        assert rounds == {0, 1, 2}
        # Every unordered pair exactly once
        seen = {frozenset({h.pk, a.pk}) for _, h, a in pairs}
        assert len(seen) == 6
        expected = {
            frozenset({entries[i].pk, entries[j].pk}) for i in range(4) for j in range(i + 1, 4)
        }
        assert seen == expected

    def test_odd_n_phantom_each_team_sits_once(self):
        entries = self._entries(5)
        pairs = _berger_pairings_for_group(entries, rr_legs=1)
        # 5 rounds x 2 real matches per round = 10
        assert len(pairs) == 10
        rounds = {rnd for rnd, *_ in pairs}
        assert rounds == {0, 1, 2, 3, 4}
        # Each team plays in exactly 4 rounds (sits 1 round)
        played_in = {e.pk: set() for e in entries}
        for rnd, home, away in pairs:
            played_in[home.pk].add(rnd)
            played_in[away.pk].add(rnd)
        for pk, rnds in played_in.items():
            assert len(rnds) == 4, f"Team {pk} plays in {rnds}"

    def test_odd_n_home_away_diff_within_two(self):
        """For odd n the phantom padding breaks the strict ±1 balance
        the even-n case enjoys: a team sitting out a round also sits
        out one scheduled home/away slot, so the total diff can reach
        ±2. Pin the actual promise so a future refactor doesn't
        silently regress to a larger skew."""
        entries = self._entries(5)
        pairs = _berger_pairings_for_group(entries, rr_legs=1)
        home = {e.pk: 0 for e in entries}
        away = {e.pk: 0 for e in entries}
        for _, h, a in pairs:
            home[h.pk] += 1
            away[a.pk] += 1
        for pk in home:
            assert abs(home[pk] - away[pk]) <= 2

    def test_home_away_balance_within_one(self):
        """n=6 is the smallest even n where the textbook (round + i) % 2
        orientation rule yields diff >= 2 for at least one team. Pinning
        the test at n=6 means a future revert to the textbook rule
        would fail here, preventing a silent regression."""
        entries = self._entries(6)
        pairs = _berger_pairings_for_group(entries, rr_legs=1)
        home_count = {e.pk: 0 for e in entries}
        away_count = {e.pk: 0 for e in entries}
        for _, home, away in pairs:
            home_count[home.pk] += 1
            away_count[away.pk] += 1
        for pk in home_count:
            assert abs(home_count[pk] - away_count[pk]) <= 1

    def test_legs_2_doubles_every_first_leg_pair(self):
        entries = self._entries(4)
        legs1 = _berger_pairings_for_group(entries, rr_legs=1)
        legs2 = _berger_pairings_for_group(entries, rr_legs=2)
        assert len(legs2) == 2 * len(legs1)
        # Every first-leg (home, away) has a mirror (away, home) in the
        # second half with round >= n-1.
        first_half = {(h.pk, a.pk) for _, h, a in legs1}
        second_half = {(h.pk, a.pk) for rnd, h, a in legs2 if rnd >= 3}
        assert first_half == {(a, h) for (h, a) in second_half}


@pytest.mark.django_db
class TestRoundRobinPersistence:
    def test_n_eq_4_creates_six_matches(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for i in range(4):
            StageEntryFactory(stage=stage, seed=i + 1)
        matches = generate_round_robin(stage)
        assert len(matches) == 6
        assert Match.objects.filter(stage=stage).count() == 6
        # Every pair plays exactly once.
        seen = {
            frozenset({m.home_team_id, m.away_team_id}) for m in Match.objects.filter(stage=stage)
        }
        assert len(seen) == 6

    def test_returned_matches_are_in_sequence_order(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for i in range(4):
            StageEntryFactory(stage=stage, seed=i + 1)
        matches = generate_round_robin(stage)
        sequences = [m.sequence for m in matches]
        assert sequences == sorted(sequences)
        assert sequences == list(range(1, 7))

    def test_match_codes_are_auto_generated(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for i in range(4):
            StageEntryFactory(stage=stage, seed=i + 1)
        matches = generate_round_robin(stage)
        for m in matches:
            assert m.code
            assert m.code.startswith(f"{stage.league.abbrev}#{stage.order}:")
            assert not m.is_bye

    def test_status_is_scheduled(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for i in range(4):
            StageEntryFactory(stage=stage, seed=i + 1)
        matches = generate_round_robin(stage)
        for m in matches:
            assert m.status == Match.Status.SCHEDULED

    def test_group_is_copied_from_entry(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for i in range(4):
            StageEntryFactory(stage=stage, group=7, seed=i + 1)
        matches = generate_round_robin(stage)
        for m in matches:
            assert m.group == 7

    def test_frozen_at_set_on_active_entries_only(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for i in range(4):
            StageEntryFactory(stage=stage, seed=i + 1)
        # Add a withdrawn entry — must NOT be frozen.
        withdrawn = StageEntryFactory(stage=stage, seed=5)
        withdrawn.status = StageEntry.Status.WITHDRAWN
        withdrawn.save()
        before = timezone.now()
        generate_round_robin(stage)
        active = stage.entries.filter(status=StageEntry.Status.ACTIVE)
        for e in active:
            assert e.frozen_at is not None
            assert e.frozen_at >= before
        withdrawn.refresh_from_db()
        assert withdrawn.frozen_at is None

    def test_frozen_at_preserves_existing_timestamp(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        entries = [StageEntryFactory(stage=stage, seed=i + 1) for i in range(4)]
        # Pre-stamp one entry so the generator's filter skips it.
        # frozen_at must satisfy the CHECK constraint frozen_at >= entered_at,
        # so use the entry's own entered_at as the pinned reference time.
        entries[0].refresh_from_db()
        pinned_time = entries[0].entered_at
        StageEntry.objects.filter(pk=entries[0].pk).update(frozen_at=pinned_time)
        generate_round_robin(stage)
        entries[0].refresh_from_db()
        assert entries[0].frozen_at == pinned_time

    def test_n_eq_1_no_matches_but_stage_still_frozen(self, caplog):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        entry = StageEntryFactory(stage=stage, seed=1)
        with caplog.at_level("WARNING", logger="soccer.fixtures.round_robin"):
            matches = generate_round_robin(stage)
        assert matches == []
        assert Match.objects.filter(stage=stage).count() == 0
        entry.refresh_from_db()
        assert entry.frozen_at is not None
        assert any("only 1 active entry" in rec.message for rec in caplog.records)

    def test_n_eq_2_legs_1_one_match(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        StageEntryFactory(stage=stage, seed=1)
        StageEntryFactory(stage=stage, seed=2)
        matches = generate_round_robin(stage)
        assert len(matches) == 1

    def test_n_eq_2_legs_2_two_matches_swapped(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=2)
        StageEntryFactory(stage=stage, seed=1)
        StageEntryFactory(stage=stage, seed=2)
        matches = generate_round_robin(stage)
        assert len(matches) == 2
        m1, m2 = matches
        assert (m1.home_team_id, m1.away_team_id) == (m2.away_team_id, m2.home_team_id)
        assert m1.code != m2.code
