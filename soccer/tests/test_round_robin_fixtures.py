"""Tests for the round-robin fixture generator (#20)."""

from unittest import mock

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db.models import QuerySet
from django.utils import timezone

from core.models import Stage, StageEntry
from core.tests.factories import StageEntryFactory, StageFactory
from soccer.fixtures import FixtureGenerationError, generate_round_robin
from soccer.fixtures.round_robin import _berger_pairings_for_group
from soccer.models import STAGE_TYPE_SWISS, Match
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory


def _rr_stage(*, count, rr_legs=1, group=None):
    """Build an RR stage with ``count`` active entries seeded 1..count.

    Returns ``(stage, entries)``. ``group`` defaults to ``None``
    (ungrouped) to match the majority of existing tests. Callers
    that need to inspect the SoccerStageConfig can re-fetch it via
    ``stage.soccer_config``.
    """
    stage = StageFactory()
    SoccerStageConfigFactory(stage=stage, rr_legs=rr_legs)
    entries = [StageEntryFactory(stage=stage, group=group, seed=i + 1) for i in range(count)]
    return stage, entries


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

    def test_refuses_unsupported_rr_legs(self):
        """Regression: _berger_pairings_for_group silently treats
        rr_legs > 1 as 2 legs, so rr_legs=3 would produce 2 legs
        but predict 3x the match count.  _assert_rr_config must
        reject unsupported values before the generator runs.

        The DB CHECK constraint (soccer_stageconfig_rr_legs_valid)
        prevents writing rr_legs=3 via the ORM, so we mock the
        soccer_config attribute on the stage to return a config
        with rr_legs=3 in-memory.
        """
        stage, _ = _rr_stage(count=4, rr_legs=1)
        config = stage.soccer_config
        fake_config = mock.MagicMock(spec=config, rr_legs=3)
        with (
            mock.patch.object(
                type(stage),
                "soccer_config",
                new_callable=mock.PropertyMock,
                return_value=fake_config,
            ),
            pytest.raises(FixtureGenerationError, match="not in"),
        ):
            generate_round_robin(stage)

    def test_refuses_stage_with_zero_stage_entries(self):
        """A stage with no StageEntry rows at all would silently
        return an empty match list under the old policy because
        _active_entries_by_group produces an empty dict and the
        per-group-empty guard never fires. Spec §7.1 wants an
        explicit error."""
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        with pytest.raises(FixtureGenerationError, match="no StageEntry rows"):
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
        """For odd ``n`` the current orientation rule yields up to ``±2``
        skew. Perfect ``0`` balance is theoretically achievable (each
        team plays ``n-1`` matches, which is even for odd ``n``) but
        the phantom's rotating position combined with the ``i % 2``
        inner-pair rule leaves the skew at ``±2``. Tighter balancing
        is future work; pin ``<= 2`` so a regression to a larger skew
        is still caught."""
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

    def test_n_eq_4_exact_pairings_oracle(self):
        """Pin the full (round, home_seed, away_seed) oracle for n=4.

        The invariant tests above ("every pair plays once",
        "home/away balance within +/-1") pass under multiple distinct
        orientation rules — including the buggy (round + i) % 2 one
        that the shipped code corrects. This oracle locks down the
        actual shipped output so a silent swap to a different
        orientation rule is caught even when the invariants are
        still satisfied.
        """
        entries = self._entries(4)
        seed_of = {e.pk: e.seed for e in entries}
        pairs = _berger_pairings_for_group(entries, rr_legs=1)
        actual = [(rnd, seed_of[h.pk], seed_of[a.pk]) for rnd, h, a in pairs]
        expected = [
            (0, 1, 4),
            (0, 3, 2),
            (1, 3, 1),
            (1, 2, 4),
            (2, 1, 2),
            (2, 4, 3),
        ]
        assert actual == expected

    @pytest.mark.parametrize("n", [2, 3, 4, 5, 6, 7, 8])
    @pytest.mark.parametrize("rr_legs", [1, 2])
    def test_berger_invariants_for_small_group_sizes(self, n, rr_legs):
        """Every unordered pair appears exactly ``rr_legs`` times;
        for ``rr_legs=2`` every ordered pair has its swap partner."""
        entries = self._entries(n)
        pairs = _berger_pairings_for_group(entries, rr_legs=rr_legs)

        expected_first_leg_pairs = n * (n - 1) // 2
        assert len(pairs) == expected_first_leg_pairs * rr_legs

        for _, home, away in pairs:
            assert home.pk != away.pk

        unordered = {}
        ordered = set()
        for _, home, away in pairs:
            key = frozenset({home.pk, away.pk})
            unordered[key] = unordered.get(key, 0) + 1
            ordered.add((home.pk, away.pk))
        expected_unordered = {
            frozenset({entries[i].pk, entries[j].pk}) for i in range(n) for j in range(i + 1, n)
        }
        assert set(unordered) == expected_unordered
        assert set(unordered.values()) == {rr_legs}

        if rr_legs == 2:
            for home, away in ordered:
                assert (away, home) in ordered


@pytest.mark.django_db
class TestRoundRobinPersistence:
    def test_n_eq_4_creates_six_matches(self):
        stage, _entries = _rr_stage(count=4)
        matches = generate_round_robin(stage)
        assert len(matches) == 6
        assert Match.objects.filter(stage=stage).count() == 6
        # Every pair plays exactly once.
        seen = {
            frozenset({m.home_team_id, m.away_team_id}) for m in Match.objects.filter(stage=stage)
        }
        assert len(seen) == 6

    def test_returned_matches_are_in_sequence_order(self):
        stage, _entries = _rr_stage(count=4)
        matches = generate_round_robin(stage)
        sequences = [m.sequence for m in matches]
        assert sequences == sorted(sequences)
        assert sequences == list(range(1, 7))

    def test_returned_matches_are_persisted_instances(self):
        """A broken implementation could return freshly constructed
        Match rows that were never committed. Assert identity: the
        returned objects have pks and round-trip to the DB."""
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        StageEntryFactory(stage=stage, seed=1)
        StageEntryFactory(stage=stage, seed=2)

        matches = generate_round_robin(stage)
        assert len(matches) == 1
        assert matches[0].pk is not None

        persisted = Match.objects.get(pk=matches[0].pk)
        assert persisted.sequence == matches[0].sequence
        assert persisted.home_team_id == matches[0].home_team_id
        assert persisted.away_team_id == matches[0].away_team_id

    def test_match_codes_are_auto_generated(self):
        stage, _entries = _rr_stage(count=4)
        matches = generate_round_robin(stage)
        for m in matches:
            assert m.code
            assert m.code.startswith(f"{stage.league.abbrev}#{stage.order}:")
            assert not m.is_bye

    def test_status_is_scheduled(self):
        stage, _entries = _rr_stage(count=4)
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

    def test_n_eq_1_warning_call_does_not_depend_on_log_propagation(self):
        """caplog works only when the logger propagates to pytest.
        If a future logging config disables propagation for
        soccer.fixtures.round_robin the caplog-based sibling test
        will silently pass. Mock the logger directly to guarantee
        we assert the warning was called, not that it was captured."""
        from soccer.fixtures import round_robin as rr

        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        StageEntryFactory(stage=stage, seed=1)

        with mock.patch.object(rr.logger, "warning") as warning:
            matches = generate_round_robin(stage)

        assert matches == []
        warning.assert_called_once()
        assert "only 1 active entry" in warning.call_args.args[0]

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


@pytest.mark.django_db
class TestRoundRobinMultiGroup:
    def test_sequence_is_round_first_across_groups(self):
        """Stage with groups 1 (n=4 → 3 rounds) and 2 (n=6 → 5 rounds),
        rr_legs=1. Spec §7 interleaving table: group-1 round 0, then
        group-2 round 0, then group-1 round 1, ... When group 1 is
        exhausted, remaining rounds carry only group-2 matches."""
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for i in range(4):
            StageEntryFactory(stage=stage, group=1, seed=i + 1)
        for i in range(6):
            StageEntryFactory(stage=stage, group=2, seed=i + 1)

        matches = generate_round_robin(stage)
        # 3 x 2 = 6 group-1 matches + 5 x 3 = 15 group-2 matches = 21
        assert len(matches) == 21
        # First two sequences belong to group 1 (round 0), next three
        # to group 2 (round 0), then group 1 round 1 again, etc.
        expected_groups = [
            *[1, 1, 2, 2, 2],  # round 0: group 1 (2) + group 2 (3)
            *[1, 1, 2, 2, 2],  # round 1
            *[1, 1, 2, 2, 2],  # round 2 — last for group 1
            *[2, 2, 2],  # round 3 — only group 2 remains
            *[2, 2, 2],  # round 4
        ]
        assert [m.group for m in matches] == expected_groups

    def test_ungrouped_stage_treated_as_single_group(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for i in range(4):
            StageEntryFactory(stage=stage, group=None, seed=i + 1)
        matches = generate_round_robin(stage)
        assert len(matches) == 6
        for m in matches:
            assert m.group is None


@pytest.mark.django_db
class TestRoundRobinAtomicity:
    def test_mid_save_failure_rolls_back_everything(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for i in range(4):
            StageEntryFactory(stage=stage, seed=i + 1)

        real_save = Match.save
        call_counter = {"n": 0}

        def flaky_save(self, *args, **kwargs):
            call_counter["n"] += 1
            if call_counter["n"] == 3:
                raise RuntimeError("simulated mid-save failure")
            return real_save(self, *args, **kwargs)

        with (
            mock.patch.object(Match, "save", flaky_save),
            pytest.raises(RuntimeError, match="simulated"),
        ):
            generate_round_robin(stage)

        assert Match.objects.filter(stage=stage).count() == 0
        for e in stage.entries.all():
            assert e.frozen_at is None

    def test_rerun_sees_matches_from_a_prior_call(self):
        """If generate_round_robin is called twice in sequence, the
        second call must hit the under-lock guard and raise, not
        silently append more matches."""
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        StageEntryFactory(stage=stage, seed=1)
        StageEntryFactory(stage=stage, seed=2)

        first = generate_round_robin(stage)
        assert len(first) == 1

        with pytest.raises(FixtureGenerationError, match="already has"):
            generate_round_robin(stage)

        assert Match.objects.filter(stage=stage).count() == 1

    def test_reads_happen_under_lock_ignoring_stale_cached_state(self):
        """A long-lived ``Stage`` instance might carry cached
        ``soccer_config`` and ``entries`` querysets in memory. The
        generator refetches under ``SELECT FOR UPDATE``, so stale
        in-memory mutations are ignored: what lands in the DB
        always reflects the committed state at lock time, not the
        caller's stale snapshot."""
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for i in range(4):
            StageEntryFactory(stage=stage, seed=i + 1)

        # Warm the ``soccer_config`` descriptor cache, then mutate
        # it in memory with a value the DB will never hold.
        _ = stage.soccer_config
        stage.soccer_config.rr_legs = 99  # nonsense; ignored under lock

        matches = generate_round_robin(stage)

        # 4 teams, rr_legs=1 → 6 matches. If the stale in-memory
        # rr_legs=99 were honoured the pairings would look nothing
        # like this.
        assert len(matches) == 6
        assert Match.objects.filter(stage=stage).count() == 6

    def test_stage_lock_targets_only_self(self):
        """Regression for the production 500 ``FOR UPDATE cannot be
        applied to the nullable side of an outer join``.

        The locked-stage fetch joins ``soccer_config`` (a reverse
        OneToOne → LEFT OUTER JOIN), so on PostgreSQL a bare
        ``SELECT … FOR UPDATE`` raises ``NotSupportedError``. The
        generator must scope the lock to the Stage row with
        ``of=("self",)``. SQLite treats ``select_for_update`` as a
        no-op and emits no ``FOR UPDATE`` clause at all, so this spies
        on the actual lock query and asserts its backend-independent
        lock target rather than executing it against Postgres.
        """
        stage, _ = _rr_stage(count=4)

        captured = []
        real_get = QuerySet.get

        # The lock is taken via ``Stage.objects.select_for_update(...).get()``;
        # spy on ``.get`` to capture the lock target of every locked Stage
        # fetch. If the lock path ever stops using ``.get``, ``captured`` is
        # empty and the assertion flags it rather than silently passing.
        def spy_get(self, *args, **kwargs):
            if self.model is Stage and self.query.select_for_update:
                captured.append(self.query.select_for_update_of)
            return real_get(self, *args, **kwargs)

        with mock.patch.object(QuerySet, "get", spy_get):
            generate_round_robin(stage)

        assert captured, "generate_round_robin did not lock the Stage row"
        # Check *every* locked Stage fetch, not just the first, so a later
        # bare select_for_update() can't slip past the guard.
        assert all(of == ("self",) for of in captured), (
            f"every locked Stage fetch must use of=('self',); got {captured}. "
            "A bare select_for_update() would FOR UPDATE across the nullable "
            "soccer_config outer join and 500 on PostgreSQL"
        )

    def test_stale_stage_type_is_caught_under_lock(self):
        """A caller might hold a Stage instance that was RR at
        creation but has since been changed to Swiss/SE in the DB.
        The stage_type check must run against the locked row, not
        the caller's stale in-memory value — otherwise the
        generator would happily write RR fixtures onto what is now
        a Swiss stage."""
        from soccer.models import STAGE_TYPE_SWISS

        stage = StageFactory()  # stage_type defaults to round_robin
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for i in range(2):
            StageEntryFactory(stage=stage, seed=i + 1)

        # Someone else flipped the type to Swiss; our in-memory
        # stage.stage_type still reads 'round_robin'.
        Stage.objects.filter(pk=stage.pk).update(stage_type=STAGE_TYPE_SWISS)
        assert stage.stage_type == "round_robin"  # stale cache

        with pytest.raises(FixtureGenerationError, match="not a round-robin"):
            generate_round_robin(stage)

        assert Match.objects.filter(stage=stage).count() == 0


@pytest.mark.django_db
class TestRoundRobinSeedOrdering:
    def test_round_zero_pairs_top_seed_vs_bottom_seed(self):
        """Berger round 0 pairs seats[0] with seats[-1] (fixed vs
        last). With seeds 1..4 the top-seed entry (seed=1) plays the
        bottom-seed entry (seed=4) in round 0 — independent of the
        insertion-order id — proving the seed-first ordering."""
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        # Insert seeds in reverse order so id order != seed order.
        e4 = StageEntryFactory(stage=stage, seed=4)
        StageEntryFactory(stage=stage, seed=3)
        StageEntryFactory(stage=stage, seed=2)
        e1 = StageEntryFactory(stage=stage, seed=1)

        generate_round_robin(stage)
        # Round 0 yields two matches (sequences 1 and 2) — one of them
        # must be seed=1 vs seed=4.
        first_two = list(Match.objects.filter(stage=stage).order_by("sequence")[:2])
        top_bottom = frozenset({e1.team_id, e4.team_id})
        pairings = {frozenset({m.home_team_id, m.away_team_id}) for m in first_two}
        assert top_bottom in pairings


@pytest.mark.django_db
class TestRoundRobinActor:
    def test_actor_is_recorded_on_created_matches(self):
        """Threading a user through actor= should show up as the
        LogEntry.actor on the create LogEntries written by auditlog.
        When actor=None, actor is unattributed (null)."""
        from core.tests.factories import UserFactory

        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for i in range(4):
            StageEntryFactory(stage=stage, seed=i + 1)
        user = UserFactory()

        matches = generate_round_robin(stage, actor=user)
        assert len(matches) == 6

        match_ct = ContentType.objects.get_for_model(Match)
        log_entries = LogEntry.objects.filter(
            content_type=match_ct,
            object_pk__in=[str(m.pk) for m in matches],
            action=LogEntry.Action.CREATE,
        )
        # Every created match should have a CREATE LogEntry attributed
        # to ``user`` — the actor= kwarg is the whole point.
        assert log_entries.count() == 6
        for entry in log_entries:
            assert entry.actor_id == user.pk

    def test_actor_none_leaves_entries_unattributed(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for i in range(4):
            StageEntryFactory(stage=stage, seed=i + 1)

        matches = generate_round_robin(stage)  # actor=None default
        match_ct = ContentType.objects.get_for_model(Match)
        log_entries = LogEntry.objects.filter(
            content_type=match_ct,
            object_pk__in=[str(m.pk) for m in matches],
            action=LogEntry.Action.CREATE,
        )
        assert log_entries.count() == 6
        for entry in log_entries:
            assert entry.actor_id is None

    def test_auditlog_create_entries_include_fixture_fields(self):
        """The actor tests above prove attribution. This one proves
        the LogEntry change payload captures the fields a human
        auditor would need: stage, sequence, home_team, away_team,
        status, is_bye."""
        from core.tests.factories import UserFactory

        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        StageEntryFactory(stage=stage, seed=1)
        StageEntryFactory(stage=stage, seed=2)
        user = UserFactory()

        [match] = generate_round_robin(stage, actor=user)

        match_ct = ContentType.objects.get_for_model(Match)
        entry = LogEntry.objects.get(
            content_type=match_ct,
            object_pk=str(match.pk),
            action=LogEntry.Action.CREATE,
        )
        changes = entry.changes_dict

        assert changes["stage"][1] == str(stage.pk)
        assert changes["sequence"][1] == str(match.sequence)
        assert changes["home_team"][1] == str(match.home_team_id)
        assert changes["away_team"][1] == str(match.away_team_id)
        assert changes["status"][1] == Match.Status.SCHEDULED
        assert changes["is_bye"][1] == "False"
