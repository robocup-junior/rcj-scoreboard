"""Tests for soccer.services.auto_seed (#25).

See docs/superpowers/specs/2026-04-22-auto-seed-from-source-design.md.
"""

import logging
import threading

import pytest
from django.db import connection
from django.utils import timezone

from core.models import StageEntry
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
)
from soccer.services import (
    AutoSeedError,
    AutoSeedResult,
    AutoSeedTieAtCut,
    ConfirmedCutSnapshot,
)
from soccer.services.auto_seed import _detect_cut_tie, auto_seed_from_source
from soccer.standings import Row
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory


def _row(team, *, points, gd, h2h_p=0, h2h_gd=0, resolved=False):
    r = Row(team=team)
    r.points = points
    r.goal_diff = gd
    r.h2h_points = h2h_p
    r.h2h_goal_diff = h2h_gd
    r.resolved_by_fallback = resolved
    return r


class TestDetectCutTie:
    """Pure tie-at-cut detector tests. No DB — pass in-memory rows."""

    def test_clean_cut_no_modal(self):
        rows = [
            _row("A", points=9, gd=3),
            _row("B", points=6, gd=2),
            _row("C", points=3, gd=-1),
            _row("D", points=0, gd=-4),
        ]
        assert _detect_cut_tie(rows, n=2) == []

    def test_cut_run_with_fallback_flagged(self):
        rows = [
            _row("A", points=9, gd=3),
            _row("B", points=6, gd=2),
            _row("C", points=6, gd=2, resolved=True),
            _row("D", points=0, gd=-4),
        ]
        tied = _detect_cut_tie(rows, n=2)
        assert [t for t in tied] == ["B", "C"]

    def test_cut_run_without_fallback_not_triggered(self):
        rows = [
            _row("A", points=9, gd=3),
            _row("B", points=6, gd=2),
            _row("C", points=6, gd=2),  # not resolved_by_fallback
            _row("D", points=0, gd=-4),
        ]
        assert _detect_cut_tie(rows, n=2) == []

    def test_tie_inside_qualifying_set_not_triggered(self):
        # 3 teams tied at ranks 2,3,4 resolved via fallback, but cut
        # is at N=8 so the run is fully within the qualifying set.
        rows = [_row("T0", points=99, gd=99)]
        rows += [_row(f"T{i}", points=50, gd=0, resolved=(i > 1)) for i in range(1, 4)]
        rows += [_row(f"T{i}", points=40 - i, gd=-i) for i in range(4, 9)]
        assert _detect_cut_tie(rows, n=8) == []

    def test_tie_entirely_below_cut_not_triggered(self):
        rows = [
            _row("A", points=9, gd=3),
            _row("B", points=6, gd=2),
            _row("C", points=3, gd=-1),
            _row("D", points=3, gd=-1, resolved=True),
        ]
        assert _detect_cut_tie(rows, n=2) == []

    def test_a_equals_n_never_triggers(self):
        rows = [
            _row("A", points=6, gd=2),
            _row("B", points=6, gd=2, resolved=True),
        ]
        assert _detect_cut_tie(rows, n=2) == []

    def test_three_way_run_spanning_cut(self):
        rows = [
            _row("A", points=9, gd=3),
            _row("B", points=4, gd=0),
            _row("C", points=4, gd=0, resolved=True),
            _row("D", points=4, gd=0, resolved=True),
            _row("E", points=0, gd=-3),
        ]
        tied = _detect_cut_tie(rows, n=3)
        assert tied == ["B", "C", "D"]


def test_error_types_are_importable():
    assert issubclass(AutoSeedTieAtCut, AutoSeedError)
    assert AutoSeedResult.__dataclass_fields__.keys() == {"entries", "tied_at_cut"}


def test_service_function_is_importable():
    assert callable(auto_seed_from_source)


def _se_target_with_source(*, source, se_bracket_size=4):
    """Build an SE target Stage with soccer_config pointing at ``source``.

    Uses SoccerStageConfigFactory then .update() so we don't have to
    pre-create the source before the target's order. Callers that
    care about order should pass ``source.order`` explicitly when
    building the target stage.
    """
    from soccer.models import SoccerStageConfig

    target = StageFactory(
        stage_type=STAGE_TYPE_SINGLE_ELIM,
        league=source.league,
        order=source.order + 1,
    )
    SoccerStageConfigFactory(stage=target, se_bracket_size=se_bracket_size)
    SoccerStageConfig.objects.filter(stage=target).update(seed_source_stage=source)
    return target


def _make_source_with_two_teams(order=1, league=None):
    """Minimal source stage with two active entries; matches optional.

    Handy for preflight tests that don't need scored matches.
    """
    source = StageFactory(
        stage_type=STAGE_TYPE_SINGLE_ELIM,
        order=order,
        league=league if league else LeagueFactory(),
    )
    SoccerStageConfigFactory(stage=source, se_bracket_size=2)
    for _ in range(2):
        StageEntryFactory(stage=source)
    return source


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


@pytest.mark.django_db
class TestSourceInvariantsPreflight:
    def test_refuses_cross_league_source(self):
        t = TournamentFactory()
        league_a = LeagueFactory(tournament=t)
        league_b = LeagueFactory(tournament=t)
        source = StageFactory(league=league_a, order=1)
        target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM, league=league_b, order=2)
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.filter(stage=target).update(seed_source_stage=source)

        with pytest.raises(AutoSeedError, match="same league"):
            auto_seed_from_source(target)

    def test_refuses_source_order_after_target(self):
        source = StageFactory(order=10)
        target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM, league=source.league, order=5)
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.filter(stage=target).update(seed_source_stage=source)

        with pytest.raises(AutoSeedError, match="before"):
            auto_seed_from_source(target)

    def test_refuses_self_seeded_source(self):
        """seed_source_stage == target would self-reference; not
        physically constructible via clean() but worth a defensive check."""
        target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.filter(stage=target).update(seed_source_stage=target)

        with pytest.raises(AutoSeedError, match="itself"):
            auto_seed_from_source(target)


@pytest.mark.django_db
class TestTargetStatePreflight:
    def test_refuses_when_target_has_completed_match(self):
        source = _make_source_with_two_teams()
        target = _se_target_with_source(source=source)
        home_team = TeamFactory(league=target.league)
        away_team = TeamFactory(league=target.league)
        m = MatchFactory(stage=target, home_team=home_team, away_team=away_team)
        m.status = Match.Status.COMPLETED
        m.home_goals = 1
        m.away_goals = 0
        m.reported_by = UserFactory()
        m.reported_at = timezone.now()
        m.save()

        with pytest.raises(AutoSeedError, match="reset fixtures"):
            auto_seed_from_source(target)

    def test_refuses_when_target_has_scheduled_match(self):
        source = _make_source_with_two_teams()
        target = _se_target_with_source(source=source)
        MatchFactory(stage=target)

        with pytest.raises(AutoSeedError, match="reset fixtures"):
            auto_seed_from_source(target)

    def test_refuses_when_target_has_advanced_entry(self):
        source = _make_source_with_two_teams()
        target = _se_target_with_source(source=source)
        StageEntryFactory(stage=target, status=StageEntry.Status.ADVANCED)

        with pytest.raises(AutoSeedError, match="advanced"):
            auto_seed_from_source(target)

    def test_refuses_when_target_has_eliminated_entry(self):
        source = _make_source_with_two_teams()
        target = _se_target_with_source(source=source)
        StageEntryFactory(stage=target, status=StageEntry.Status.ELIMINATED)

        with pytest.raises(AutoSeedError, match="eliminated"):
            auto_seed_from_source(target)

    def test_refuses_when_target_has_frozen_entries(self):
        """Frozen entries must be released via the explicit unfreeze
        view (audit-logged). Auto-seed refuses to wipe them silently."""
        source = _make_source_with_two_teams()
        target = _se_target_with_source(source=source)
        entry = StageEntryFactory(stage=target)
        target.entries.filter(pk=entry.pk).update(frozen_at=timezone.now())

        with pytest.raises(AutoSeedError, match="frozen"):
            auto_seed_from_source(target)


@pytest.mark.django_db
class TestSourceIncompletePreflight:
    def test_refuses_when_source_has_scheduled_match(self):
        source = _make_source_with_two_teams()
        MatchFactory(stage=source)  # scheduled, not completed
        target = _se_target_with_source(source=source)

        with pytest.raises(AutoSeedError, match="scheduled"):
            auto_seed_from_source(target)

    def test_allows_source_with_only_completed_matches(self):
        source = _make_source_with_two_teams()
        # Give both source teams a completed H2H so the preflight
        # passes; deeper behaviour is exercised in later tasks.
        entries = list(source.entries.all())
        m = MatchFactory(stage=source, home_team=entries[0].team, away_team=entries[1].team)
        m.status = Match.Status.COMPLETED
        m.home_goals = 3
        m.away_goals = 1
        m.reported_by = UserFactory()
        m.reported_at = timezone.now()
        m.save()
        target = _se_target_with_source(source=source, se_bracket_size=2)

        result = auto_seed_from_source(target)
        assert result.entries

    def test_allows_source_with_cancelled_or_forfeited_matches(self):
        source = _make_source_with_two_teams()
        entries = list(source.entries.all())
        m = MatchFactory(stage=source, home_team=entries[0].team, away_team=entries[1].team)
        m.status = Match.Status.CANCELLED
        m.save()
        target = _se_target_with_source(source=source, se_bracket_size=2)

        result = auto_seed_from_source(target)
        assert result.entries


def _scored_source(*, n_teams, n_qualifying_matches=None, league=None):
    """Build a source SE stage with ``n_teams`` active entries and a
    fully-played single-leg round-robin between them.

    Returns (source_stage, team_list). Teams play in name order: team
    i beats team j iff i < j, score 1:0 — this yields a clean,
    deterministic standings order for assertions.
    """
    from soccer.models import STAGE_TYPE_ROUND_ROBIN

    if league is None:
        league = LeagueFactory()
    source = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN, league=league, order=1)
    SoccerStageConfigFactory(stage=source, rr_legs=1)
    teams = [
        TeamFactory(league=league, name=f"T{i}", start_number=i) for i in range(1, n_teams + 1)
    ]
    for t in teams:
        StageEntryFactory(stage=source, team=t)
    reporter = UserFactory()
    for i, home in enumerate(teams):
        for away in teams[i + 1 :]:
            m = MatchFactory(stage=source, home_team=home, away_team=away)
            m.status = Match.Status.COMPLETED
            m.home_goals = 1
            m.away_goals = 0
            m.reported_by = reporter
            m.reported_at = timezone.now()
            m.save()
    return source, teams


@pytest.mark.django_db
class TestSupplyCheck:
    def test_refuses_when_supply_short(self):
        source, _ = _scored_source(n_teams=3)
        target = _se_target_with_source(source=source, se_bracket_size=4)

        with pytest.raises(AutoSeedError) as exc:
            auto_seed_from_source(target)
        msg = str(exc.value)
        assert "N=4" in msg
        assert "A=3" in msg
        assert "shrink" in msg.lower() or "reactivate" in msg.lower()

    def test_supply_exactly_equal_passes_supply_check(self):
        source, _ = _scored_source(n_teams=4)
        target = _se_target_with_source(source=source, se_bracket_size=4)

        result = auto_seed_from_source(target)
        assert len(result.entries) == 4

    def test_supply_excess_passes_supply_check(self):
        source, _ = _scored_source(n_teams=6)
        target = _se_target_with_source(source=source, se_bracket_size=4)

        result = auto_seed_from_source(target)
        assert len(result.entries) == 4


@pytest.mark.django_db(transaction=True)
class TestHappyPath:
    def test_seeds_top_n_from_source_standings(self):
        source, _teams = _scored_source(n_teams=6)
        target = _se_target_with_source(source=source, se_bracket_size=4)

        result = auto_seed_from_source(target)

        entries = list(target.entries.order_by("seed").select_related("team"))
        assert len(entries) == 4
        # Teams play "i beats j iff i<j" so the rank order is T1..T6.
        # Top 4 → T1,T2,T3,T4 seeded 1..4.
        assert [e.team.name for e in entries] == ["T1", "T2", "T3", "T4"]
        assert [e.seed for e in entries] == [1, 2, 3, 4]
        assert all(e.status == StageEntry.Status.ACTIVE for e in entries)
        assert result.entries == entries
        assert result.tied_at_cut == []

    def test_stamps_auto_seeded_at(self):
        source, _ = _scored_source(n_teams=4)
        target = _se_target_with_source(source=source, se_bracket_size=4)
        assert target.soccer_config.auto_seeded_at is None

        auto_seed_from_source(target)

        target.soccer_config.refresh_from_db()
        assert target.soccer_config.auto_seeded_at is not None

    def test_ignores_source_ranks_beyond_n(self):
        source, _ = _scored_source(n_teams=10)
        target = _se_target_with_source(source=source, se_bracket_size=4)

        auto_seed_from_source(target)

        assert target.entries.count() == 4

    def test_withdrawn_source_entries_count_in_supply(self):
        # 4-team source where T4 withdrew after one loss.
        source, teams = _scored_source(n_teams=4)
        source.entries.filter(team=teams[3]).update(status=StageEntry.Status.WITHDRAWN)
        target = _se_target_with_source(source=source, se_bracket_size=4)

        result = auto_seed_from_source(target)

        assert len(result.entries) == 4
        # T4 remains in the ranked output and still gets a seed.
        names = {e.team.name for e in result.entries}
        assert "T4" in names


def _source_with_cut_tie(league=None):
    """Build a 3-team source stage whose rank-2/rank-3 are tied on
    every sporting criterion and split only by start_number.

    Classic 3-cycle: A>B, B>C, C>A — all 1W-1L-0D, GD=0, H2H-equal.
    With N=2 target, ranks 2 and 3 straddle the cut and the fallback
    decides qualification. Start numbers are distinct so the fallback
    is deterministic.

    Returns (source, teams_a_b_c).
    """
    if league is None:
        league = LeagueFactory()
    source = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN, league=league, order=1)
    SoccerStageConfigFactory(stage=source, rr_legs=1)
    a = TeamFactory(league=league, name="A", start_number=1)
    b = TeamFactory(league=league, name="B", start_number=2)
    c = TeamFactory(league=league, name="C", start_number=3)
    for t in (a, b, c):
        StageEntryFactory(stage=source, team=t)
    reporter = UserFactory()
    for home, away in ((a, b), (b, c), (c, a)):
        m = MatchFactory(stage=source, home_team=home, away_team=away)
        m.status = Match.Status.COMPLETED
        m.home_goals = 1
        m.away_goals = 0
        m.reported_by = reporter
        m.reported_at = timezone.now()
        m.save()
    return source, (a, b, c)


@pytest.mark.django_db(transaction=True)
class TestTieAtCutGate:
    def test_tie_at_cut_raises_without_confirmation(self):
        source, (_a, _b, _c) = _source_with_cut_tie()
        target = _se_target_with_source(source=source, se_bracket_size=2)

        with pytest.raises(AutoSeedTieAtCut) as exc:
            auto_seed_from_source(target)

        tied_names = {t.name for t in exc.value.tied_teams}
        # All three teams are tied; B and C straddle the cut with A
        # tied into the same run.
        assert tied_names == {"A", "B", "C"}
        assert exc.value.cut_position == 2
        assert target.entries.count() == 0  # no writes

    def test_confirm_cut_matching_snapshot_proceeds(self):
        """A snapshot matching the live (cut_position, tied_ids,
        qualifying_ids) bypasses the gate and commits."""
        source, (a, b, c) = _source_with_cut_tie()
        target = _se_target_with_source(source=source, se_bracket_size=2)

        snapshot = ConfirmedCutSnapshot(
            cut_position=2,
            tied_ids=frozenset({a.pk, b.pk, c.pk}),
            qualifying_ids=frozenset({a.pk, b.pk}),
        )
        result = auto_seed_from_source(target, confirm_cut=snapshot)

        assert len(result.entries) == 2
        assert len(result.tied_at_cut) == 3
        # Fallback orders by start_number ASC → A, B seeded 1,2.
        assert [e.team.name for e in result.entries] == ["A", "B"]

    def test_confirm_cut_mismatched_tied_ids_raises(self):
        """Host confirmed a tied set that differs from the current
        one; service re-raises so the modal re-renders."""
        source, (a, b, _c) = _source_with_cut_tie()
        target = _se_target_with_source(source=source, se_bracket_size=2)

        snapshot = ConfirmedCutSnapshot(
            cut_position=2,
            tied_ids=frozenset({a.pk, b.pk}),  # missing c
            qualifying_ids=frozenset({a.pk, b.pk}),
        )
        with pytest.raises(AutoSeedTieAtCut):
            auto_seed_from_source(target, confirm_cut=snapshot)
        assert target.entries.count() == 0

    def test_confirm_cut_mismatched_qualifying_ids_raises(self):
        """Same tied set, but a different top-N qualifying set
        means the host agreed to a different outcome. Service
        re-raises. This is the Round-2-identified footgun: same
        {A,B,C} tie, but if a new top-1 team shifts which pair
        qualifies, the commit should NOT proceed silently."""
        source, (a, b, c) = _source_with_cut_tie()
        target = _se_target_with_source(source=source, se_bracket_size=2)

        snapshot = ConfirmedCutSnapshot(
            cut_position=2,
            tied_ids=frozenset({a.pk, b.pk, c.pk}),
            qualifying_ids=frozenset({a.pk, c.pk}),  # wrong — live is {a, b}
        )
        with pytest.raises(AutoSeedTieAtCut):
            auto_seed_from_source(target, confirm_cut=snapshot)
        assert target.entries.count() == 0

    def test_confirm_cut_none_raises_on_tie(self):
        """Plain no-confirm behaviour: service raises on any tie."""
        source, _ = _source_with_cut_tie()
        target = _se_target_with_source(source=source, se_bracket_size=2)

        with pytest.raises(AutoSeedTieAtCut):
            auto_seed_from_source(target)
        assert target.entries.count() == 0

    def test_confirm_cut_noop_without_tie(self):
        """Passing any confirmation on a clean source is harmless."""
        source, _ = _scored_source(n_teams=4)
        target = _se_target_with_source(source=source, se_bracket_size=4)

        snapshot = ConfirmedCutSnapshot(
            cut_position=4,
            tied_ids=frozenset(),
            qualifying_ids=frozenset(),
        )
        result = auto_seed_from_source(target, confirm_cut=snapshot)

        assert len(result.entries) == 4
        assert result.tied_at_cut == []

    def test_tie_inside_qualifying_set_does_not_trigger(self):
        """Fallback tie at rank 2 vs 3 with N=8 — still qualifies, no modal."""
        source, teams = _scored_source(n_teams=8)
        # Engineer a tie between T2 and T3 by making their H2H a draw;
        # this gives them equal points (6), equal GD (5+1-0-0), etc.
        t2, t3 = teams[1], teams[2]
        h2h = Match.objects.get(stage=source, home_team=t2, away_team=t3)
        h2h.home_goals = 0
        h2h.away_goals = 0
        h2h.save()

        target = _se_target_with_source(source=source, se_bracket_size=8)

        # No tie-at-cut — the tied run is within the qualifying set.
        result = auto_seed_from_source(target)
        assert len(result.entries) == 8
        assert result.tied_at_cut == []


@pytest.mark.django_db(transaction=True)
class TestCrossLeagueGuard:
    def test_refuses_source_entry_with_foreign_league_team(self):
        """bulk_create bypasses StageEntry.clean, so the service has
        to re-check the team-league invariant itself; otherwise an
        admin-inserted foreign-league source entry would propagate."""
        source, teams = _scored_source(n_teams=4)
        # Re-point one source entry's team to a foreign league via raw
        # UPDATE — mimics a corrupt admin action that bypassed clean().
        foreign_league = LeagueFactory()
        foreign_team = TeamFactory(league=foreign_league, name="Foreign")
        source.entries.filter(team=teams[0]).update(team=foreign_team)

        target = _se_target_with_source(source=source, se_bracket_size=4)

        with pytest.raises(AutoSeedError, match="different league"):
            auto_seed_from_source(target)

        # No writes on the target — the guard fires before delete+insert.
        assert target.entries.count() == 0


@pytest.mark.django_db(transaction=True)
class TestIdempotentRerun:
    def test_rerun_after_source_result_flip(self):
        source, teams = _scored_source(n_teams=4)
        target = _se_target_with_source(source=source, se_bracket_size=4)

        result1 = auto_seed_from_source(target)
        first_seeds = [(e.team.name, e.seed) for e in result1.entries]
        assert [t for t, s in first_seeds] == ["T1", "T2", "T3", "T4"]

        # Flip T2 vs T1: instead of T1 beating T2, T2 beats T1 (and others).
        # After flip: T2 beats T1,T3,T4 (9pts), T1 beats T3,T4 (6pts), etc.
        # This makes T2 rank #1 instead of T1.
        m = Match.objects.get(stage=source, home_team=teams[0], away_team=teams[1])
        m.home_goals = 0  # T1 home, T2 away
        m.away_goals = 1
        m.home_points = None  # Clear points so they're recalculated on save()
        m.away_points = None
        m.save()

        result2 = auto_seed_from_source(target)
        second_seeds = [(e.team.name, e.seed) for e in result2.entries]

        assert second_seeds[0][0] == "T2"  # T2 now seeded #1
        # Result entries should show T2 at position 0
        assert target.entries.count() == 4

    def test_rerun_replaces_manual_entries(self):
        source, _teams = _scored_source(n_teams=4)
        target = _se_target_with_source(source=source, se_bracket_size=4)
        # Simulate a host adding a manual entry before auto-seed.
        extra_team = TeamFactory(league=target.league, name="Extra")
        StageEntryFactory(stage=target, team=extra_team, seed=99)

        auto_seed_from_source(target)

        names = list(target.entries.values_list("team__name", flat=True))
        assert "Extra" not in names  # manual entry replaced, per spec §4.1
        assert target.entries.count() == 4


@pytest.mark.django_db(transaction=True)
class TestAuditAndLogging:
    def test_actor_attaches_auditlog_user(self):
        from auditlog.models import LogEntry
        from django.contrib.contenttypes.models import ContentType

        source, _ = _scored_source(n_teams=4)
        target = _se_target_with_source(source=source, se_bracket_size=4)
        user = UserFactory()

        auto_seed_from_source(target, actor=user)

        ct = ContentType.objects.get_for_model(StageEntry)
        entry = target.entries.first()
        log = LogEntry.objects.filter(
            content_type=ct,
            object_pk=str(entry.pk),
            action=LogEntry.Action.CREATE,
        ).first()
        # bulk_create bypasses auditlog per §2.4 — no CREATE entry
        # expected. Confirm explicitly so a later flip to per-row
        # create() is caught.
        assert log is None

    def test_logs_info_line_with_expected_fields(self, caplog):
        source, _ = _scored_source(n_teams=4)
        target = _se_target_with_source(source=source, se_bracket_size=4)
        user = UserFactory()

        with caplog.at_level(logging.INFO, logger="soccer.services.auto_seed"):
            auto_seed_from_source(target, actor=user)

        messages = [r.message for r in caplog.records if r.name.endswith("auto_seed")]
        assert any(
            f"target={target.pk}" in m
            and f"source={source.pk}" in m
            and "N=4" in m
            and "A=4" in m
            and "tied_at_cut=0" in m
            and "confirmed=False" in m
            and f"actor={user.username}" in m
            for m in messages
        )

    def test_logs_error_on_supply_short(self, caplog):
        source, _ = _scored_source(n_teams=2)
        target = _se_target_with_source(source=source, se_bracket_size=4)

        with (
            caplog.at_level(logging.ERROR, logger="soccer.services.auto_seed"),
            pytest.raises(AutoSeedError),
        ):
            auto_seed_from_source(target)

        error_msgs = [r.message for r in caplog.records if r.levelname == "ERROR"]
        assert any("A=2" in m and "N=4" in m for m in error_msgs)


@pytest.mark.django_db(transaction=True)
class TestConcurrency:
    @pytest.mark.skipif(
        connection.vendor != "postgresql",
        reason="select_for_update is a documented no-op on SQLite.",
    )
    def test_concurrent_seed_serialises_on_stage_lock(self):
        """Two parallel auto_seed calls on the same target serialise
        on the target Stage row; end state is exactly N entries, no
        duplicates."""
        source, _ = _scored_source(n_teams=4)
        target = _se_target_with_source(source=source, se_bracket_size=4)

        errors = []
        barrier = threading.Barrier(2)

        def run():
            barrier.wait()
            try:
                auto_seed_from_source(target)
            except Exception as exc:
                errors.append(exc)

        t1 = threading.Thread(target=run)
        t2 = threading.Thread(target=run)
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        assert not errors, errors
        assert target.entries.count() == 4
        seeds = list(target.entries.values_list("seed", flat=True))
        assert sorted(seeds) == [1, 2, 3, 4]
