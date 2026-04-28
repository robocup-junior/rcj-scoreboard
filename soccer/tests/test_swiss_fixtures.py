"""Tests for the Swiss fixture generator (#22).

Mirrors the structure of ``test_round_robin_fixtures.py``.
"""

import pytest
from django.core.exceptions import ValidationError

from core.models import StageEntry, StageRound
from core.tests.factories import StageEntryFactory, StageFactory, StageRoundFactory
from soccer.fixtures import FixtureGenerationError, generate_swiss_round
from soccer.fixtures.swiss import prior_bye_team_ids, select_bye
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SWISS,
    Match,
)
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory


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

    def test_refuses_when_at_max_rounds(self):
        """Already generated swiss_rounds rounds → refuse."""
        stage, _ = _swiss_stage(n=4, swiss_rounds=1)
        generate_swiss_round(stage)
        with pytest.raises(FixtureGenerationError, match="configured maximum"):
            generate_swiss_round(stage)

    def test_refuses_when_previous_round_incomplete(self):
        """Previous round has a SCHEDULED match → refuse."""
        stage, _ = _swiss_stage(n=4, swiss_rounds=3)
        generate_swiss_round(stage)
        with pytest.raises(FixtureGenerationError, match="unplayed match"):
            generate_swiss_round(stage)

    def test_refuses_empty_previous_round(self):
        """The generator must refuse to advance over an empty StageRound
        (zero matches), even though such a row has zero unplayed matches.
        Empty rounds indicate corrupted/hand-created state, not a
        legitimately complete previous round.
        """
        stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        for _ in range(4):
            StageEntryFactory(stage=stage, status=StageEntry.Status.ACTIVE)
        # Hand-create an empty round 1.
        StageRoundFactory(stage=stage, index=1)

        with pytest.raises(FixtureGenerationError) as excinfo:
            generate_swiss_round(stage)
        assert "no matches" in str(excinfo.value).lower()

    def test_accepts_all_cancelled_previous_round(self):
        """An all-cancelled previous round IS legitimately complete --
        it's the host's recovery path after a bad round was rolled back.
        The guard must allow this case so a round of cancelled matches
        does not block tournament progress.
        """
        stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        teams = [
            StageEntryFactory(stage=stage, status=StageEntry.Status.ACTIVE).team for _ in range(4)
        ]
        rd1 = StageRoundFactory(stage=stage, index=1)
        # All round-1 matches cancelled.
        MatchFactory(
            stage=stage,
            stage_round=rd1,
            home_team=teams[0],
            away_team=teams[1],
            status=Match.Status.CANCELLED,
        )
        MatchFactory(
            stage=stage,
            stage_round=rd1,
            home_team=teams[2],
            away_team=teams[3],
            status=Match.Status.CANCELLED,
        )

        rd2 = generate_swiss_round(stage)
        assert rd2.index == 2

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
        t = [_FakeTeam(i + 1, f"T{i + 1}") for i in range(5)]
        # active_ranked is highest-rank-first (spec convention).
        # Lowest-ranked = last element.
        picked = select_bye(t, prior_bye_team_ids=set())
        assert picked is t[-1]

    def test_skips_team_with_prior_bye(self):
        t = [_FakeTeam(i + 1, f"T{i + 1}") for i in range(5)]
        picked = select_bye(t, prior_bye_team_ids={t[-1].pk})
        assert picked is t[-2]

    def test_returns_none_when_all_had_byes(self):
        t = [_FakeTeam(i + 1, f"T{i + 1}") for i in range(3)]
        picked = select_bye(t, prior_bye_team_ids={x.pk for x in t})
        assert picked is None


@pytest.mark.django_db
class TestSwissRound1:
    def test_even_n_no_bye(self):
        """N=4 → 2 matches, no bye row."""
        stage, _ = _swiss_stage(n=4, swiss_rounds=3)
        round_ = generate_swiss_round(stage)
        matches = list(round_.matches.all())
        assert len(matches) == 2
        assert not any(m.is_bye for m in matches)
        assert round_.index == 1

    def test_odd_n_single_bye(self):
        """N=5 → 2 regular matches + 1 bye; exactly 3 Match rows."""
        stage, _ = _swiss_stage(n=5, swiss_rounds=3)
        round_ = generate_swiss_round(stage)
        matches = list(round_.matches.all())
        assert len(matches) == 3
        byes = [m for m in matches if m.is_bye]
        assert len(byes) == 1
        assert byes[0].away_team_id is None

    def test_bye_canonicalized_to_10_0_points_win(self):
        stage, _ = _swiss_stage(n=3, swiss_rounds=3)
        round_ = generate_swiss_round(stage)
        bye = round_.matches.get(is_bye=True)
        t = stage.league.tournament
        assert bye.status == Match.Status.COMPLETED
        assert bye.home_goals == 10
        assert bye.away_goals == 0
        assert bye.home_points == t.points_win
        assert bye.away_points == 0

    def test_matches_all_reference_the_new_round(self):
        stage, _ = _swiss_stage(n=4, swiss_rounds=3)
        round_ = generate_swiss_round(stage)
        for m in round_.matches.all():
            assert m.stage_round_id == round_.pk
            assert m.stage_id == stage.pk

    def test_every_team_in_exactly_one_match(self):
        stage, _ = _swiss_stage(n=6, swiss_rounds=3)
        round_ = generate_swiss_round(stage)
        touched = []
        for m in round_.matches.all():
            touched.append(m.home_team_id)
            if m.away_team_id is not None:
                touched.append(m.away_team_id)
        assert sorted(touched) == sorted(stage.entries.values_list("team_id", flat=True))

    def test_sequence_contiguous_from_1(self):
        stage, _ = _swiss_stage(n=4, swiss_rounds=3)
        round_ = generate_swiss_round(stage)
        seqs = sorted(m.sequence for m in round_.matches.all())
        assert seqs == [1, 2]

    def test_freezes_active_entries(self):
        from django.utils import timezone

        stage, entries = _swiss_stage(n=4, swiss_rounds=3)
        for e in entries:
            assert e.frozen_at is None
        before = timezone.now()
        generate_swiss_round(stage)
        for e in stage.entries.all():
            assert e.frozen_at is not None
            assert e.frozen_at >= before

    def test_determinism_same_setup_same_result(self):
        """Two stages built with identical seeding produce the same
        ``frozenset``-unordered pairings. We compare pair-sets (not
        sequences) because the orientation rule may flip by pair
        index, but the team partition must match."""
        from core.tests.factories import LeagueFactory, TournamentFactory

        def _build(tournament):
            league = LeagueFactory(tournament=tournament)
            stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
            SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
            for i in range(5):
                StageEntryFactory(stage=stage, seed=i + 1)
            return stage

        t = TournamentFactory()
        stage_a = _build(t)
        stage_b = _build(t)
        r_a = generate_swiss_round(stage_a)
        r_b = generate_swiss_round(stage_b)

        # Canonicalize by team *seed*, not pk — pks differ across the
        # two stages but seeds 1..5 are identical.
        def _pair_set(round_):
            seed_by_team = {e.team_id: e.seed for e in round_.stage.entries.all()}
            return {
                frozenset(
                    seed_by_team[t] for t in (m.home_team_id, m.away_team_id) if t is not None
                )
                for m in round_.matches.all()
            }

        assert _pair_set(r_a) == _pair_set(r_b)

    def test_ordered_pairing_is_deterministic(self):
        """Stronger than ``test_determinism_same_setup_same_result`` —
        pins the full ordered sequence of ``(seed_home, seed_away,
        sequence)`` tuples. Guards against an accidental reorder in
        ``standings.compute``'s total-order fallback that would leave
        unordered set equality passing while changing the actual
        pairing shape (and therefore the stable match codes hosts see
        in the UI / CSV / schedule)."""
        from core.tests.factories import LeagueFactory, TournamentFactory

        def _build(tournament):
            league = LeagueFactory(tournament=tournament)
            stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
            SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
            for i in range(5):
                StageEntryFactory(stage=stage, seed=i + 1)
            return stage

        t = TournamentFactory()
        stage_a = _build(t)
        stage_b = _build(t)
        r_a = generate_swiss_round(stage_a)
        r_b = generate_swiss_round(stage_b)

        def _ordered(round_):
            seed_by_team = {e.team_id: e.seed for e in round_.stage.entries.all()}
            return [
                (
                    seed_by_team.get(m.home_team_id),
                    seed_by_team.get(m.away_team_id),
                    m.sequence,
                )
                for m in round_.matches.order_by("sequence")
            ]

        assert _ordered(r_a) == _ordered(r_b)


def _play_out_round(round_, results):
    """Mark every match in ``round_`` as completed.

    ``results`` is a ``{frozenset({home_team_id, away_team_id}): (h, a)}``
    dict of goal scores. Byes are auto-completed by Match.save() and
    need no entry here. Raises KeyError if a regular match's pair is
    missing from ``results``.
    """
    from django.utils import timezone

    from core.tests.factories import UserFactory

    user = UserFactory()
    for m in round_.matches.all():
        if m.is_bye:
            continue
        key = frozenset({m.home_team_id, m.away_team_id})
        h, a = results[key]
        m.home_goals = h
        m.away_goals = a
        m.status = Match.Status.COMPLETED
        m.reported_by = user
        m.reported_at = timezone.now()
        m.save()


@pytest.mark.django_db
class TestSwissRoundK:
    def test_no_rematch_in_round_2(self):
        stage, _ = _swiss_stage(n=4, swiss_rounds=3)
        r1 = generate_swiss_round(stage)
        # Arbitrary non-draw results so standings differentiate:
        results = {}
        for m in r1.matches.filter(is_bye=False):
            results[frozenset({m.home_team_id, m.away_team_id})] = (3, 0)
        _play_out_round(r1, results)

        r2 = generate_swiss_round(stage)
        round1_pairs = {
            frozenset({m.home_team_id, m.away_team_id}) for m in r1.matches.filter(is_bye=False)
        }
        round2_pairs = {
            frozenset({m.home_team_id, m.away_team_id}) for m in r2.matches.filter(is_bye=False)
        }
        assert round1_pairs.isdisjoint(round2_pairs)
        assert r2.index == 2

    def test_bye_rotates_to_team_without_a_bye(self):
        stage, _ = _swiss_stage(n=5, swiss_rounds=5)
        r1 = generate_swiss_round(stage)
        r1_bye_team = r1.matches.get(is_bye=True).home_team_id
        # Score the non-bye matches so round 2 has real standings:
        results = {}
        for m in r1.matches.filter(is_bye=False):
            results[frozenset({m.home_team_id, m.away_team_id})] = (3, 0)
        _play_out_round(r1, results)

        r2 = generate_swiss_round(stage)
        r2_bye_team = r2.matches.get(is_bye=True).home_team_id
        assert r2_bye_team != r1_bye_team

    def test_cancelled_match_frees_pair_for_later_rounds(self):
        """Spec: cancelled matches do NOT count as played — host can
        re-pair the same teams later."""
        stage, _ = _swiss_stage(n=4, swiss_rounds=3)
        r1 = generate_swiss_round(stage)
        # Cancel one match and forfeit the others so round 2 can be
        # generated. Cancelled does NOT fill the pair.
        cancelled = r1.matches.filter(is_bye=False).first()
        cancelled.status = Match.Status.CANCELLED
        cancelled.save()
        # Score the remaining matches.
        from django.utils import timezone

        from core.tests.factories import UserFactory

        user = UserFactory()
        for m in r1.matches.exclude(pk=cancelled.pk):
            if m.is_bye:
                continue
            m.home_goals = 1
            m.away_goals = 0
            m.status = Match.Status.COMPLETED
            m.reported_by = user
            m.reported_at = timezone.now()
            m.save()

        generate_swiss_round(stage)
        cancelled_pair = frozenset({cancelled.home_team_id, cancelled.away_team_id})
        # The cancelled pair is eligible to be re-paired (not guaranteed,
        # but the played-pairs set no longer contains it).
        from soccer.fixtures.swiss import _played_pairs

        assert cancelled_pair not in _played_pairs(stage)


@pytest.mark.django_db
class TestSwissNoRematchProperty:
    """Run a full-length Swiss for N ∈ {2..6} and assert the hard
    invariants hold at the end."""

    def _run_full_swiss(self, n, swiss_rounds):
        """Generate every round of an n-team Swiss, filling in scores
        deterministically between rounds so standings differentiate."""
        from django.utils import timezone

        from core.tests.factories import UserFactory

        stage, _ = _swiss_stage(n=n, swiss_rounds=swiss_rounds)
        user = UserFactory()
        rounds = []
        for _ in range(swiss_rounds):
            r = generate_swiss_round(stage)
            rounds.append(r)
            for m in r.matches.all():
                if m.is_bye:
                    continue
                # Deterministic: lower-pk team wins 2:1.
                low = min(m.home_team_id, m.away_team_id)
                m.home_goals = 2 if m.home_team_id == low else 1
                m.away_goals = 1 if m.home_team_id == low else 2
                m.status = Match.Status.COMPLETED
                m.reported_by = user
                m.reported_at = timezone.now()
                m.save()
        return stage, rounds

    @pytest.mark.parametrize("n,rounds", [(2, 1), (3, 3), (4, 3), (5, 5), (6, 5)])
    def test_no_pair_repeats_and_at_most_one_bye_per_team(self, n, rounds):
        stage, _ = self._run_full_swiss(n=n, swiss_rounds=rounds)

        regular = Match.objects.filter(stage=stage, is_bye=False)
        pair_counts: dict[frozenset, int] = {}
        for m in regular:
            pair = frozenset({m.home_team_id, m.away_team_id})
            pair_counts[pair] = pair_counts.get(pair, 0) + 1
        assert all(count == 1 for count in pair_counts.values()), (
            f"N={n}: duplicate pairs {pair_counts!r}"
        )

        bye_counts: dict[int, int] = {}
        for m in Match.objects.filter(stage=stage, is_bye=True):
            bye_counts[m.home_team_id] = bye_counts.get(m.home_team_id, 0) + 1
        assert all(count == 1 for count in bye_counts.values()), (
            f"N={n}: some team got >1 bye {bye_counts!r}"
        )

    def test_n2_single_round(self):
        """N=2 even → swiss_rounds_max = 1; single match, no bye."""
        stage, rounds = self._run_full_swiss(n=2, swiss_rounds=1)
        assert len(rounds) == 1
        assert Match.objects.filter(stage=stage).count() == 1
        assert Match.objects.filter(stage=stage, is_bye=True).count() == 0


@pytest.mark.django_db
class TestSwissFailureModes:
    def test_no_rematch_free_solution_fails_and_rolls_back(self):
        """Force a state where the only pairing for round K is a
        rematch. Generator must raise and leave no StageRound /
        Match rows."""
        from django.utils import timezone

        from core.tests.factories import UserFactory

        # Pre-seed a N=4 stage at swiss_rounds=4 (one past max_rounds_for(4)=3).
        # The factory bypasses clean() — this simulates a host override /
        # data-migration bypass so we can drive the generator into the
        # impossible-pairing state round 4 forces.
        stage, _entries = _swiss_stage(n=4, swiss_rounds=4)
        user = UserFactory()

        # Use the generator for the first 3 rounds (they are feasible).
        prev_pairs = set()
        for _ in range(3):
            r = generate_swiss_round(stage)
            for m in r.matches.all():
                if m.is_bye:
                    continue
                prev_pairs.add(frozenset({m.home_team_id, m.away_team_id}))
                low = min(m.home_team_id, m.away_team_id)
                m.home_goals = 2 if m.home_team_id == low else 1
                m.away_goals = 1 if m.home_team_id == low else 2
                m.status = Match.Status.COMPLETED
                m.reported_by = user
                m.reported_at = timezone.now()
                m.save()

        # After 3 rounds, every pair among 4 teams has played exactly
        # once. Round 4 must rematch → generator must fail cleanly.
        rounds_before = StageRound.objects.filter(stage=stage).count()
        matches_before = Match.objects.filter(stage=stage).count()
        with pytest.raises(FixtureGenerationError, match="cannot be paired without rematches"):
            generate_swiss_round(stage)
        # Transaction rollback — no new StageRound or Match rows.
        assert StageRound.objects.filter(stage=stage).count() == rounds_before
        assert Match.objects.filter(stage=stage).count() == matches_before

    def test_all_teams_had_bye_fails_cleanly(self):
        """N=3, every team has already had a bye → round 4 (if somehow
        allowed) fails at the bye-selection gate."""
        from django.utils import timezone

        from core.tests.factories import UserFactory

        stage, _entries = _swiss_stage(n=3, swiss_rounds=4)
        user = UserFactory()
        # Play out the three feasible rounds — all teams get a bye.
        for _ in range(3):
            r = generate_swiss_round(stage)
            for m in r.matches.all():
                if m.is_bye:
                    continue
                low = min(m.home_team_id, m.away_team_id)
                m.home_goals = 2 if m.home_team_id == low else 1
                m.away_goals = 1 if m.home_team_id == low else 2
                m.status = Match.Status.COMPLETED
                m.reported_by = user
                m.reported_at = timezone.now()
                m.save()

        rounds_before = StageRound.objects.filter(stage=stage).count()
        matches_before = Match.objects.filter(stage=stage).count()
        with pytest.raises(FixtureGenerationError, match="already received a bye"):
            generate_swiss_round(stage)
        assert StageRound.objects.filter(stage=stage).count() == rounds_before
        assert Match.objects.filter(stage=stage).count() == matches_before


@pytest.mark.django_db
class TestSwissWithdrawal:
    def test_withdrawn_team_not_paired_after_withdrawal(self):
        """Withdraw a team after round 1. Round 2 must exclude them
        from pairing; parity flips correctly (N=5 → N=4 → even, no
        bye for round 2)."""
        from django.utils import timezone

        from core.tests.factories import UserFactory

        stage, entries = _swiss_stage(n=5, swiss_rounds=3)
        user = UserFactory()
        r1 = generate_swiss_round(stage)
        for m in r1.matches.all():
            if m.is_bye:
                continue
            m.home_goals, m.away_goals = 2, 1
            m.status = Match.Status.COMPLETED
            m.reported_by = user
            m.reported_at = timezone.now()
            m.save()

        # Withdraw one active entry.
        victim = entries[0]
        victim.status = StageEntry.Status.WITHDRAWN
        victim.save()

        r2 = generate_swiss_round(stage)
        active_now = stage.entries.filter(status=StageEntry.Status.ACTIVE).count()
        assert active_now == 4
        # N=4 even → no bye in round 2.
        assert not r2.matches.filter(is_bye=True).exists()
        # Withdrawn team must not appear in any new Match row.
        for m in r2.matches.all():
            assert m.home_team_id != victim.team_id
            assert m.away_team_id != victim.team_id


@pytest.mark.django_db
class TestSwissActor:
    def test_actor_attributed_on_matches_and_round(self):
        from auditlog.models import LogEntry
        from django.contrib.contenttypes.models import ContentType

        from core.tests.factories import UserFactory

        stage, _ = _swiss_stage(n=4, swiss_rounds=3)
        user = UserFactory()

        round_ = generate_swiss_round(stage, actor=user)
        matches = list(round_.matches.all())

        match_ct = ContentType.objects.get_for_model(Match)
        match_entries = LogEntry.objects.filter(
            content_type=match_ct,
            object_pk__in=[str(m.pk) for m in matches],
            action=LogEntry.Action.CREATE,
        )
        assert match_entries.count() == len(matches)
        for entry in match_entries:
            assert entry.actor_id == user.pk

        round_ct = ContentType.objects.get_for_model(StageRound)
        [round_entry] = LogEntry.objects.filter(
            content_type=round_ct,
            object_pk=str(round_.pk),
            action=LogEntry.Action.CREATE,
        )
        assert round_entry.actor_id == user.pk

    def test_actor_none_leaves_entries_unattributed(self):
        from auditlog.models import LogEntry
        from django.contrib.contenttypes.models import ContentType

        stage, _ = _swiss_stage(n=4, swiss_rounds=3)
        round_ = generate_swiss_round(stage)  # actor=None default

        match_ct = ContentType.objects.get_for_model(Match)
        match_entries = LogEntry.objects.filter(
            content_type=match_ct,
            object_pk__in=[str(m.pk) for m in round_.matches.all()],
            action=LogEntry.Action.CREATE,
        )
        for entry in match_entries:
            assert entry.actor_id is None

        round_ct = ContentType.objects.get_for_model(StageRound)
        round_entries = LogEntry.objects.filter(
            content_type=round_ct,
            object_pk=str(round_.pk),
            action=LogEntry.Action.CREATE,
        )
        for entry in round_entries:
            assert entry.actor_id is None


@pytest.mark.django_db
class TestSwissConsistencyGuards:
    """Paranoid-mode guards surfaced by codex round 1."""

    def test_standings_missing_active_team_fails_cleanly(self, monkeypatch):
        """If ``standings.compute`` loses an active team (bug/race/data
        corruption), the generator must refuse rather than silently
        skip it."""
        import soccer.standings as standings_mod

        stage, _ = _swiss_stage(n=4, swiss_rounds=3)
        real_compute = standings_mod.compute  # capture before patching

        def _lossy_compute(s):
            rows = real_compute(s)
            return rows[:-1]  # drop the lowest-ranked row

        monkeypatch.setattr(standings_mod, "compute", _lossy_compute)
        with pytest.raises(FixtureGenerationError, match="disagrees with standings"):
            generate_swiss_round(stage)
        # Rollback: no StageRound, no Match rows.
        assert StageRound.objects.filter(stage=stage).count() == 0
        assert Match.objects.filter(stage=stage).count() == 0

    def test_played_pairs_ignores_contamination_without_stage_round(self):
        """A Match with stage_round=NULL in a Swiss stage (e.g. landed
        via bulk_update bypass) must not poison the played-pairs set.
        The generator-level filter on ``stage_round__isnull=False``
        is defence in depth: Match.save() already rejects such rows,
        but raw writes can bypass."""
        from soccer.fixtures.swiss import _played_pairs

        stage, _ = _swiss_stage(n=4, swiss_rounds=3)
        # Generate round 1 legitimately (all 2 pairs in stage_round 1).
        r1 = generate_swiss_round(stage)
        # Now simulate contamination: raw-update a match to null out
        # stage_round. bulk_update bypasses Match.save() validation.
        m = r1.matches.filter(is_bye=False).first()
        Match.objects.filter(pk=m.pk).update(stage_round=None)

        # _played_pairs should IGNORE that contaminated row.
        pairs = _played_pairs(stage)
        assert frozenset({m.home_team_id, m.away_team_id}) not in pairs

    def test_dfs_budget_exhaustion_surfaces_clean_error(self, monkeypatch):
        """If the DFS recursion budget is exhausted (pathological
        state) the generator must raise a host-facing error, not
        hang. We simulate exhaustion by clamping the budget down."""
        from soccer.fixtures import swiss as swiss_mod

        monkeypatch.setattr(swiss_mod, "_DFS_PAIR_CALL_LIMIT", 0)
        stage, _ = _swiss_stage(n=4, swiss_rounds=3)
        with pytest.raises(FixtureGenerationError, match="iteration budget"):
            generate_swiss_round(stage)
        # Rollback.
        assert StageRound.objects.filter(stage=stage).count() == 0
        assert Match.objects.filter(stage=stage).count() == 0


@pytest.mark.django_db
class TestSwissDeletionSemantics:
    """Confirms RESTRICT on ``Match.stage_round`` does not block the
    common-ancestor delete path. ``Stage.delete()`` cascades to both
    Match (via ``Match.stage``) and StageRound (via
    ``StageRound.stage``); Django's collector evaluates RESTRICT by
    checking whether the SAME delete run removes every referring row,
    and since both CASCADE edges fire together the RESTRICT edge is
    satisfied. Without this test a future reshape of the FK topology
    (e.g., flipping Match.stage_round to PROTECT) would silently
    break Stage deletion."""

    def test_stage_delete_cascades_through_swiss_rounds_and_matches(self):
        stage, _ = _swiss_stage(n=4, swiss_rounds=3)
        generate_swiss_round(stage)
        assert StageRound.objects.filter(stage=stage).count() == 1
        assert Match.objects.filter(stage=stage).count() == 2
        stage.delete()
        assert StageRound.objects.count() == 0
        assert Match.objects.count() == 0

    def test_deleting_stage_round_while_matches_exist_is_restricted(self):
        """Direct StageRound deletion must be blocked while matches
        reference it — this is the RESTRICT semantics on
        ``Match.stage_round``."""
        from django.db.models.deletion import RestrictedError

        stage, _ = _swiss_stage(n=4, swiss_rounds=3)
        round_ = generate_swiss_round(stage)
        with pytest.raises(RestrictedError):
            round_.delete()


# ---------------------------------------------------------------------------
# Public helper tests (#54)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_prior_bye_team_ids_returns_team_ids_of_bye_rows():
    stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
    e = StageEntryFactory(stage=stage)
    rd = StageRoundFactory(stage=stage, index=1)
    MatchFactory(
        stage=stage,
        stage_round=rd,
        home_team=e.team,
        away_team=None,
        is_bye=True,
        status=Match.Status.SCHEDULED,
    )
    assert prior_bye_team_ids(stage) == {e.team.pk}


def test_select_bye_picks_lowest_ranked_team_without_prior_bye():
    from types import SimpleNamespace

    teams = [SimpleNamespace(pk=i) for i in (10, 11, 12, 13)]
    # Highest-ranked first; team 13 already had a bye; team 12 should win.
    chosen = select_bye(teams, prior_bye_team_ids={13})
    assert chosen.pk == 12


def test_select_bye_returns_none_when_every_team_has_had_a_bye():
    from types import SimpleNamespace

    teams = [SimpleNamespace(pk=i) for i in (10, 11)]
    assert select_bye(teams, prior_bye_team_ids={10, 11}) is None


@pytest.mark.django_db
def test_previous_round_status_none_for_target_1():
    from soccer.fixtures import previous_round_status

    stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
    s = previous_round_status(stage, target_round_index=1)
    assert s.state == "none"
    assert s.previous_index is None


@pytest.mark.django_db
def test_previous_round_status_none_when_round_row_missing():
    from soccer.fixtures import previous_round_status

    stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
    # No StageRound exists, but caller asks about target 5.
    s = previous_round_status(stage, target_round_index=5)
    assert s.state == "none"
    assert s.previous_index == 4


@pytest.mark.django_db
def test_previous_round_status_empty_for_zero_match_round():
    from soccer.fixtures import previous_round_status

    stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
    StageRoundFactory(stage=stage, index=1)  # no matches
    s = previous_round_status(stage, target_round_index=2)
    assert s.state == "empty"
    assert s.previous_index == 1
    assert s.outstanding == 0


@pytest.mark.django_db
def test_previous_round_status_incomplete_for_scheduled_match():
    from soccer.fixtures import previous_round_status

    stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
    e1 = StageEntryFactory(stage=stage)
    e2 = StageEntryFactory(stage=stage)
    rd1 = StageRoundFactory(stage=stage, index=1)
    MatchFactory(
        stage=stage,
        stage_round=rd1,
        home_team=e1.team,
        away_team=e2.team,
        status=Match.Status.SCHEDULED,
    )
    s = previous_round_status(stage, target_round_index=2)
    assert s.state == "incomplete"
    assert s.outstanding == 1


@pytest.mark.django_db
def test_previous_round_status_ok_when_all_completed():
    from django.utils import timezone

    from core.tests.factories import UserFactory
    from soccer.fixtures import previous_round_status

    stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
    e1 = StageEntryFactory(stage=stage)
    e2 = StageEntryFactory(stage=stage)
    rd1 = StageRoundFactory(stage=stage, index=1)
    MatchFactory(
        stage=stage,
        stage_round=rd1,
        home_team=e1.team,
        away_team=e2.team,
        status=Match.Status.COMPLETED,
        home_goals=2,
        away_goals=1,
        reported_by=UserFactory(),
        reported_at=timezone.now(),
    )
    s = previous_round_status(stage, target_round_index=2)
    assert s.state == "ok"
