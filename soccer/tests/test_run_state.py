"""Tests for the stage run-state service (#48)."""

import datetime

import pytest
from django.utils import timezone

from core.models import Stage, StageEntry
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    StageRoundFactory,
    TeamFactory,
    UserFactory,
)
from soccer import run_state
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
)
from soccer.services.auto_seed import AutoSeedError, auto_seed_from_source
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory


def test_public_surface_exported():
    """The import surface #48 promises must exist."""
    assert hasattr(run_state, "IneligibilityReason")
    assert hasattr(run_state, "CutInfo")
    assert hasattr(run_state, "StageRunState")
    assert callable(run_state.get_stage_run_state)
    assert callable(run_state.current_stage_for_league)


def _completed(stage, home_goals, away_goals):
    """Seed a COMPLETED match — status=COMPLETED additionally requires
    ``reported_by`` + ``reported_at``, so wrap MatchFactory to set them."""
    return MatchFactory(
        stage=stage,
        status=Match.Status.COMPLETED,
        home_goals=home_goals,
        away_goals=away_goals,
        reported_by=UserFactory(),
        reported_at=timezone.now(),
    )


def _reported(stage, status, *, home_goals=None, away_goals=None):
    """Seed a terminal match (FORFEITED, WITHDRAWN_FORFEIT, COMPLETED)
    with the reported_by + reported_at fields Match.clean() requires.

    Per Match model invariants:
    - FORFEITED: points must be (points_win:0) or (0:points_win); goals
      are unconstrained. Default to a home-win shape (3:0 goals, 3:0
      points) unless the caller overrides.
    - WITHDRAWN_FORFEIT: additionally requires goals=0:0 — force them
      regardless of caller-supplied defaults.
    - COMPLETED: defaults to auto-computed points; goals default to 3:0.
    """
    t = stage.league.tournament
    kwargs = {
        "stage": stage,
        "status": status,
        "reported_by": UserFactory(),
        "reported_at": timezone.now(),
    }
    if status == Match.Status.WITHDRAWN_FORFEIT:
        # Goals MUST be 0:0 for withdrawn_forfeit regardless of caller.
        kwargs["home_goals"] = 0
        kwargs["away_goals"] = 0
        kwargs["home_points"] = t.points_win
        kwargs["away_points"] = 0
    elif status == Match.Status.FORFEITED:
        kwargs["home_goals"] = 3 if home_goals is None else home_goals
        kwargs["away_goals"] = 0 if away_goals is None else away_goals
        kwargs["home_points"] = t.points_win
        kwargs["away_points"] = 0
    else:  # COMPLETED or any other caller-driven status
        kwargs["home_goals"] = 3 if home_goals is None else home_goals
        kwargs["away_goals"] = 0 if away_goals is None else away_goals
    return MatchFactory(**kwargs)


@pytest.mark.django_db
class TestCurrentStageForLeague:
    def test_empty_league_returns_none(self):
        league = LeagueFactory()
        assert run_state.current_stage_for_league(league) is None

    def test_all_draft_no_matches_returns_none(self):
        league = LeagueFactory()
        StageFactory(league=league, order=0, status=Stage.Status.DRAFT)
        StageFactory(league=league, order=1, status=Stage.Status.DRAFT)
        assert run_state.current_stage_for_league(league) is None

    def test_first_open_stage_with_matches_wins(self):
        league = LeagueFactory()
        s0 = StageFactory(league=league, order=0, status=Stage.Status.COMPLETE)
        s1 = StageFactory(league=league, order=1, status=Stage.Status.OPEN)
        s2 = StageFactory(league=league, order=2, status=Stage.Status.DRAFT)
        # s0 has matches but is COMPLETE; s1 has matches and is OPEN
        _completed(s0, 1, 0)
        MatchFactory(stage=s1)  # scheduled — "not complete"
        del s2
        assert run_state.current_stage_for_league(league) == s1

    def test_falls_back_to_highest_ordered_with_matches(self):
        """No stage is incomplete-with-matches; return the most recent
        stage that has any matches (the one hosts most likely want to
        review)."""
        league = LeagueFactory()
        s0 = StageFactory(league=league, order=0, status=Stage.Status.COMPLETE)
        s1 = StageFactory(league=league, order=1, status=Stage.Status.COMPLETE)
        _completed(s0, 1, 0)
        _completed(s1, 2, 1)
        assert run_state.current_stage_for_league(league) == s1

    def test_bye_only_stage_does_not_count_as_having_matches(self):
        """A stage whose only matches are byes is treated as empty for
        default-view purposes — there is nothing to show a host."""
        league = LeagueFactory()
        s0 = StageFactory(league=league, order=0, status=Stage.Status.OPEN)
        MatchFactory(stage=s0, is_bye=True, away_team=None)
        assert run_state.current_stage_for_league(league) is None

    def test_different_league_isolated(self):
        league_a = LeagueFactory()
        league_b = LeagueFactory()
        sa = StageFactory(league=league_a, order=0, status=Stage.Status.OPEN)
        MatchFactory(stage=sa)
        assert run_state.current_stage_for_league(league_b) is None
        assert run_state.current_stage_for_league(league_a) == sa

    def test_complete_stage_with_scheduled_match_is_live(self):
        """Stage.status=COMPLETE but a scheduled non-bye match exists.
        The match-derived rule must still surface this stage as live —
        stale status columns don't override run-state truth."""
        league = LeagueFactory()
        s0 = StageFactory(league=league, order=0, status=Stage.Status.COMPLETE)
        MatchFactory(stage=s0, status=Match.Status.SCHEDULED)
        assert run_state.current_stage_for_league(league) == s0

    def test_open_stage_with_only_terminal_matches_is_not_live(self):
        """Stage.status=OPEN but all matches are terminal. The live
        predicate is purely match-derived — no SCHEDULED, not live."""
        league = LeagueFactory()
        s0 = StageFactory(league=league, order=0, status=Stage.Status.OPEN)
        _completed(s0, 1, 0)
        # Falls through to the 'highest-ordered with any non-bye matches'
        # branch, which still returns s0 (no other stages in the league).
        assert run_state.current_stage_for_league(league) == s0

    def test_live_stage_beats_later_with_scheduled_match(self):
        """Two stages both have scheduled matches; earliest wins."""
        league = LeagueFactory()
        s0 = StageFactory(league=league, order=0, status=Stage.Status.OPEN)
        s1 = StageFactory(league=league, order=1, status=Stage.Status.OPEN)
        MatchFactory(stage=s0, status=Match.Status.SCHEDULED)
        MatchFactory(stage=s1, status=Match.Status.SCHEDULED)
        assert run_state.current_stage_for_league(league) == s0


@pytest.mark.django_db
class TestMatchCounts:
    def test_all_scheduled_not_complete(self):
        stage = StageFactory()
        for _ in range(3):
            MatchFactory(stage=stage, status=Match.Status.SCHEDULED)
        rs = run_state.get_stage_run_state(stage)
        assert rs.total == 3
        assert rs.bye_count == 0
        assert rs.by_status[Match.Status.SCHEDULED] == 3
        assert rs.blocking_count == 3
        assert rs.is_complete is False

    def test_all_terminal_is_complete(self):
        stage = StageFactory()
        _completed(stage, 1, 0)
        _reported(stage, Match.Status.FORFEITED)
        _reported(stage, Match.Status.WITHDRAWN_FORFEIT)
        rs = run_state.get_stage_run_state(stage)
        assert rs.blocking_count == 0
        assert rs.is_complete is True

    def test_cancelled_does_not_block(self):
        stage = StageFactory()
        _completed(stage, 1, 0)
        MatchFactory(stage=stage, status=Match.Status.CANCELLED)
        rs = run_state.get_stage_run_state(stage)
        assert rs.blocking_count == 0
        assert rs.is_complete is True

    def test_withdrawn_forfeit_does_not_block(self):
        stage = StageFactory()
        _reported(stage, Match.Status.WITHDRAWN_FORFEIT)
        rs = run_state.get_stage_run_state(stage)
        assert rs.blocking_count == 0
        assert rs.is_complete is True

    def test_mixed_blocking_counts_scheduled_only(self):
        stage = StageFactory()
        _completed(stage, 1, 0)
        MatchFactory(stage=stage, status=Match.Status.CANCELLED)
        _reported(stage, Match.Status.FORFEITED)
        MatchFactory(stage=stage, status=Match.Status.SCHEDULED)
        MatchFactory(stage=stage, status=Match.Status.SCHEDULED)
        rs = run_state.get_stage_run_state(stage)
        assert rs.total == 5
        assert rs.blocking_count == 2
        assert rs.is_complete is False
        assert rs.by_status[Match.Status.COMPLETED] == 1
        assert rs.by_status[Match.Status.CANCELLED] == 1
        assert rs.by_status[Match.Status.FORFEITED] == 1
        assert rs.by_status[Match.Status.SCHEDULED] == 2

    def test_byes_excluded_from_counts(self):
        stage = StageFactory()
        MatchFactory(stage=stage, is_bye=True, away_team=None)
        MatchFactory(stage=stage, is_bye=True, away_team=None)
        MatchFactory(stage=stage, status=Match.Status.SCHEDULED)
        rs = run_state.get_stage_run_state(stage)
        assert rs.total == 1  # excludes byes
        assert rs.bye_count == 2
        assert rs.blocking_count == 1
        assert rs.is_complete is False

    def test_bye_only_stage_is_complete(self):
        """A stage whose only matches are byes counts as complete
        (blocking_count=0) even though there's nothing to play."""
        stage = StageFactory()
        MatchFactory(stage=stage, is_bye=True, away_team=None)
        rs = run_state.get_stage_run_state(stage)
        assert rs.total == 0
        assert rs.bye_count == 1
        assert rs.blocking_count == 0
        assert rs.is_complete is True

    def test_empty_stage_is_complete(self):
        """Vacuously: a stage with no matches has nothing to block
        completion."""
        stage = StageFactory()
        rs = run_state.get_stage_run_state(stage)
        assert rs.total == 0
        assert rs.bye_count == 0
        assert rs.blocking_count == 0
        assert rs.is_complete is True


def _played(stage, home, away, hg, ag, *, stage_round=None):
    """Create a COMPLETED match between specified teams. Let
    Match._apply_auto_fills compute home_points/away_points from
    the tournament's points scheme.

    Pass ``stage_round`` for Swiss-typed stages (required by
    Match.clean()); round-robin and single-elim stages ignore it.
    """
    return MatchFactory(
        stage=stage,
        home_team=home,
        away_team=away,
        status=Match.Status.COMPLETED,
        home_goals=hg,
        away_goals=ag,
        reported_by=UserFactory(),
        reported_at=timezone.now(),
        stage_round=stage_round,
    )


@pytest.mark.django_db
class TestStandings:
    def test_round_robin_single_group_populates_overall_only(self):
        stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        t1, t2, t3 = [TeamFactory(league=stage.league) for _ in range(3)]
        for t in (t1, t2, t3):
            StageEntryFactory(stage=stage, team=t)
        _played(stage, t1, t2, 2, 0)  # t1 beats t2
        _played(stage, t1, t3, 2, 0)  # t1 beats t3
        _played(stage, t2, t3, 1, 1)  # t2 draws t3
        rs = run_state.get_stage_run_state(stage)
        assert len(rs.standings_overall) == 3
        assert rs.standings_overall[0].team == t1  # most points
        assert rs.standings_by_group == {}

    def test_round_robin_multi_group_populates_both(self):
        stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        teams = {}
        for group in (1, 2):
            for _ in range(2):
                team = TeamFactory(league=stage.league)
                StageEntryFactory(stage=stage, team=team, group=group)
                teams.setdefault(group, []).append(team)
        g1a, g1b = teams[1]
        g2a, g2b = teams[2]
        m1 = _played(stage, g1a, g1b, 2, 0)
        m2 = _played(stage, g2a, g2b, 1, 1)
        # Tag each match with its group so standings.compute(group=...)
        # filters correctly. _apply_auto_fills has already canonicalised
        # the other fields.
        m1.group = 1
        m1.save()
        m2.group = 2
        m2.save()
        rs = run_state.get_stage_run_state(stage)
        assert 1 in rs.standings_by_group
        assert 2 in rs.standings_by_group
        assert len(rs.standings_by_group[1]) == 2
        assert len(rs.standings_by_group[2]) == 2
        # overall aggregates all four teams
        assert len(rs.standings_overall) == 4

    def test_swiss_populates_overall_only(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
        round_1 = StageRoundFactory(stage=stage, index=1)
        t1, t2 = [TeamFactory(league=stage.league) for _ in range(2)]
        StageEntryFactory(stage=stage, team=t1)
        StageEntryFactory(stage=stage, team=t2)
        _played(stage, t1, t2, 1, 0, stage_round=round_1)
        rs = run_state.get_stage_run_state(stage)
        assert len(rs.standings_overall) == 2
        assert rs.standings_by_group == {}

    def test_swiss_with_entry_groups_still_returns_no_groups(self):
        """Defensive: a Swiss stage whose entries somehow have non-null
        group values (data bug / stale migration) must still return
        standings_by_group == {}. Swiss is structurally round-less here."""
        stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
        round_1 = StageRoundFactory(stage=stage, index=1)
        t1, t2 = [TeamFactory(league=stage.league) for _ in range(2)]
        # Force non-null group on the entries — would be a data bug in
        # practice but must not leak bogus group standings.
        StageEntryFactory(stage=stage, team=t1, group=1)
        StageEntryFactory(stage=stage, team=t2, group=1)
        _played(stage, t1, t2, 1, 0, stage_round=round_1)
        rs = run_state.get_stage_run_state(stage)
        assert len(rs.standings_overall) == 2
        assert rs.standings_by_group == {}

    def test_single_elim_has_empty_standings(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        t1, t2 = [TeamFactory(league=stage.league) for _ in range(2)]
        StageEntryFactory(stage=stage, team=t1, seed=1)
        StageEntryFactory(stage=stage, team=t2, seed=2)
        _played(stage, t1, t2, 2, 1)
        rs = run_state.get_stage_run_state(stage)
        assert rs.standings_overall == []
        assert rs.standings_by_group == {}


def _seed_source_link(target, source):
    """Wire ``target.soccer_config.seed_source_stage`` to ``source``."""
    target.soccer_config.seed_source_stage = source
    target.soccer_config.save(update_fields=["seed_source_stage"])


def _complete_rr_source(source, *, n_teams=4):
    """Build an RR source stage with ``n_teams`` all-completed matches.

    Produces a full round-robin where teams[0] dominates, teams[-1]
    trails. Ties at the cut are not guaranteed; tests that need a tie
    should craft their own matches. Returns the teams in supply order.
    """
    teams = [TeamFactory(league=source.league) for _ in range(n_teams)]
    for t in teams:
        StageEntryFactory(stage=source, team=t)
    # Round-robin all pairs once, deterministic scores for rank order.
    for i, home in enumerate(teams):
        for j, away in enumerate(teams):
            if j <= i:
                continue
            _played(source, home, away, n_teams - i, j)
    return teams


@pytest.mark.django_db
class TestNextStageEligibility:
    def _setup_pair(self, *, bracket_size=4, source_type=STAGE_TYPE_ROUND_ROBIN):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0, stage_type=source_type)
        target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=target, se_bracket_size=bracket_size)
        _seed_source_link(target, source)
        return source, target

    def test_no_next_stage_returns_reason(self):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0)
        rs = run_state.get_stage_run_state(source)
        assert rs.next_stage is None
        assert rs.next_stage_eligible is False
        assert rs.ineligibility_reason == run_state.IneligibilityReason.NO_NEXT_STAGE

    def test_target_not_single_elim(self):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0)
        target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_ROUND_ROBIN)
        rs = run_state.get_stage_run_state(source)
        assert rs.next_stage == target
        assert rs.next_stage_eligible is False
        assert rs.ineligibility_reason == run_state.IneligibilityReason.TARGET_NOT_SINGLE_ELIM

    def test_target_no_config(self):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0)
        target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
        rs = run_state.get_stage_run_state(source)
        assert rs.next_stage == target
        assert rs.ineligibility_reason == run_state.IneligibilityReason.TARGET_NO_CONFIG

    def test_target_no_seed_source(self):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0)
        target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=target)
        # leave seed_source_stage null
        rs = run_state.get_stage_run_state(source)
        assert rs.ineligibility_reason == run_state.IneligibilityReason.TARGET_NO_SEED_SOURCE

    def test_target_seed_source_other_stage(self):
        """The stage immediately after source is SE-configured but its
        seed_source_stage points at some *other* prior stage, not at
        source. Eligibility reports TARGET_SEED_SOURCE_OTHER_STAGE."""
        league = LeagueFactory()
        # Two plausible sources; neither is the target's seed source.
        other_source = StageFactory(league=league, order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
        source = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_ROUND_ROBIN)
        target = StageFactory(league=league, order=2, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        _seed_source_link(target, other_source)  # target seeds from other_source, NOT source
        rs = run_state.get_stage_run_state(source)
        assert rs.next_stage == target
        assert (
            rs.ineligibility_reason == run_state.IneligibilityReason.TARGET_SEED_SOURCE_OTHER_STAGE
        )

    def test_target_has_matches(self):
        source, target = self._setup_pair()
        _complete_rr_source(source, n_teams=4)
        # Target already has a match row — seeding refuses
        t1 = TeamFactory(league=source.league)
        t2 = TeamFactory(league=source.league)
        MatchFactory(stage=target, home_team=t1, away_team=t2)
        rs = run_state.get_stage_run_state(source)
        assert rs.ineligibility_reason == run_state.IneligibilityReason.TARGET_HAS_MATCHES

    def test_target_has_pipeline_entries(self):
        source, target = self._setup_pair()
        _complete_rr_source(source, n_teams=4)
        StageEntryFactory(
            stage=target,
            team=TeamFactory(league=source.league),
            status=StageEntry.Status.ADVANCED,
        )
        rs = run_state.get_stage_run_state(source)
        assert rs.ineligibility_reason == run_state.IneligibilityReason.TARGET_HAS_PIPELINE_ENTRIES

    def test_target_frozen(self):
        source, target = self._setup_pair()
        _complete_rr_source(source, n_teams=4)
        entry = StageEntryFactory(
            stage=target,
            team=TeamFactory(league=source.league),
        )
        # Set frozen_at after creation so the CHECK constraint
        # ``frozen_at >= entered_at`` sees a value that can't race
        # with ``auto_now_add``.
        entry.frozen_at = timezone.now() + datetime.timedelta(seconds=1)
        entry.save(update_fields=["frozen_at"])
        rs = run_state.get_stage_run_state(source)
        assert rs.ineligibility_reason == run_state.IneligibilityReason.TARGET_FROZEN

    def test_source_incomplete(self):
        source, _target = self._setup_pair()
        _complete_rr_source(source, n_teams=4)
        MatchFactory(stage=source, status=Match.Status.SCHEDULED)
        rs = run_state.get_stage_run_state(source)
        assert rs.ineligibility_reason == run_state.IneligibilityReason.SOURCE_INCOMPLETE

    def test_under_supply(self):
        source, _target = self._setup_pair(bracket_size=8)
        _complete_rr_source(source, n_teams=4)  # fewer than 8
        rs = run_state.get_stage_run_state(source)
        assert rs.ineligibility_reason == run_state.IneligibilityReason.UNDER_SUPPLY
        assert rs.next_stage_eligible is False

    def test_happy_path_eligible(self):
        source, target = self._setup_pair(bracket_size=4)
        _complete_rr_source(source, n_teams=4)
        rs = run_state.get_stage_run_state(source)
        assert rs.next_stage == target
        assert rs.next_stage_eligible is True
        assert rs.ineligibility_reason is None


@pytest.mark.django_db
class TestCutInfo:
    def _setup_eligible(self, *, n_teams=4, bracket_size=4):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
        target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=target, se_bracket_size=bracket_size)
        _seed_source_link(target, source)
        teams = _complete_rr_source(source, n_teams=n_teams)
        return source, target, teams

    def test_cut_populated_when_eligible(self):
        source, _target, _teams = self._setup_eligible(n_teams=4, bracket_size=4)
        rs = run_state.get_stage_run_state(source)
        assert rs.cut is not None
        assert rs.cut.capacity == 4
        assert len(rs.cut.qualifying_team_ids) == 4
        assert rs.cut.nonqualifying_team_ids == ()
        assert rs.cut.tied_team_ids == ()
        assert rs.cut.tie_at_cut is False

    def test_cut_qualifying_ids_in_rank_order(self):
        source, _target, _teams = self._setup_eligible(n_teams=4, bracket_size=2)
        rs = run_state.get_stage_run_state(source)
        overall = rs.standings_overall
        assert rs.cut.qualifying_team_ids == tuple(r.team.id for r in overall[:2])
        assert rs.cut.nonqualifying_team_ids == tuple(r.team.id for r in overall[2:])
        assert len(rs.cut.qualifying_team_ids) == 2
        assert len(rs.cut.nonqualifying_team_ids) == 2

    def test_cut_still_populated_under_supply(self):
        """Preview UX (#51) shows a projected cut even when the bracket
        can't be filled, so the host knows who is currently qualifying.
        next_stage_eligible remains False."""
        source, _target, _teams = self._setup_eligible(n_teams=3, bracket_size=8)
        rs = run_state.get_stage_run_state(source)
        assert rs.next_stage_eligible is False
        assert rs.ineligibility_reason == run_state.IneligibilityReason.UNDER_SUPPLY
        assert rs.cut is not None
        assert rs.cut.capacity == 8
        assert len(rs.cut.qualifying_team_ids) == 3
        assert rs.cut.nonqualifying_team_ids == ()

    def test_cut_none_when_no_next_stage(self):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0)
        rs = run_state.get_stage_run_state(source)
        assert rs.cut is None

    def test_cut_none_when_target_not_single_elim(self):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0)
        StageFactory(league=league, order=1, stage_type=STAGE_TYPE_ROUND_ROBIN)
        rs = run_state.get_stage_run_state(source)
        assert rs.cut is None

    def test_cut_none_when_target_has_no_config(self):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0)
        StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
        rs = run_state.get_stage_run_state(source)
        assert rs.cut is None

    def test_cut_none_when_seed_source_not_this_stage(self):
        """next_stage is a fully-configured SE target, but its seed source
        points at some *other* prior stage — not at us. Cut must be None
        because a cut belongs to the (source, target) pair that is
        seed-linked."""
        league = LeagueFactory()
        other_source = StageFactory(league=league, order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
        source = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_ROUND_ROBIN)
        target = StageFactory(league=league, order=2, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        _seed_source_link(target, other_source)  # target seeds from other_source, NOT source
        rs = run_state.get_stage_run_state(source)
        assert rs.next_stage == target  # target IS next_stage (smallest order > source.order)
        assert rs.cut is None

    def test_tie_at_cut_flag_set_when_fallback_resolved(self):
        """A tied run at the cut where at least one row is
        resolved_by_fallback marks tie_at_cut=True."""
        source, _target, teams = self._setup_eligible(n_teams=4, bracket_size=2)
        # Force a tie between teams[1] and teams[2] by rewriting match
        # results. t0 wins everything; t3 loses everything; t1 and t2
        # end up level on points + GD; h2h draw keeps the tie alive;
        # fallback is what separates them at the cut.
        source.matches.all().delete()
        t0, t1, t2, t3 = teams
        _played(source, t0, t1, 3, 0)
        _played(source, t0, t2, 3, 0)
        _played(source, t0, t3, 3, 0)
        _played(source, t1, t3, 2, 0)
        _played(source, t2, t3, 2, 0)
        _played(source, t1, t2, 1, 1)  # h2h draw keeps the tie alive
        rs = run_state.get_stage_run_state(source)
        # Sanity check: fallback actually triggered at the cut
        overall = rs.standings_overall
        assert overall[1].resolved_by_fallback or overall[2].resolved_by_fallback, (
            "test setup must produce a fallback-resolved tie at the cut"
        )
        assert rs.cut is not None
        assert rs.cut.tie_at_cut is True
        assert set(rs.cut.tied_team_ids) == {t1.id, t2.id}


@pytest.mark.django_db
class TestAutoSeedParity:
    """When run_state says eligible, auto_seed must succeed; when it
    says ineligible, auto_seed must refuse. Drift detector for the
    mirrored gate list."""

    def test_enum_member_count_sentinel(self):
        """Adding a new IneligibilityReason should force reviewers to
        update the parity parametrize list (or explicitly mark the new
        reason as DB-unreachable / structurally out-of-scope)."""
        assert len(list(run_state.IneligibilityReason)) == 13

    def test_happy_path_eligible_then_auto_seed_succeeds(self):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
        target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        _seed_source_link(target, source)
        _complete_rr_source(source, n_teams=4)
        rs = run_state.get_stage_run_state(source)
        assert rs.next_stage_eligible is True
        # Should not raise
        result = auto_seed_from_source(target)
        assert len(result.entries) == 4
        # Seeds are 1..4 in rank order — locks down that the service
        # seeded against the standings run_state reported.
        assert [e.seed for e in result.entries] == [1, 2, 3, 4]
        assert result.tied_at_cut == []

    @pytest.mark.parametrize(
        "gate,expected_reason",
        [
            ("target_not_se", run_state.IneligibilityReason.TARGET_NOT_SINGLE_ELIM),
            ("target_no_config", run_state.IneligibilityReason.TARGET_NO_CONFIG),
            ("target_no_seed_source", run_state.IneligibilityReason.TARGET_NO_SEED_SOURCE),
            ("target_has_matches", run_state.IneligibilityReason.TARGET_HAS_MATCHES),
            ("source_incomplete", run_state.IneligibilityReason.SOURCE_INCOMPLETE),
            ("under_supply", run_state.IneligibilityReason.UNDER_SUPPLY),
            (
                "target_seed_source_other_stage",
                run_state.IneligibilityReason.TARGET_SEED_SOURCE_OTHER_STAGE,
            ),
            (
                "target_has_pipeline_entries",
                run_state.IneligibilityReason.TARGET_HAS_PIPELINE_ENTRIES,
            ),
            ("target_frozen", run_state.IneligibilityReason.TARGET_FROZEN),
            (
                "source_standings_unordered",
                run_state.IneligibilityReason.SOURCE_STANDINGS_UNORDERED,
            ),
            (
                "unordered_and_undersupplied",
                run_state.IneligibilityReason.SOURCE_STANDINGS_UNORDERED,
            ),
        ],
    )
    def test_ineligible_reason_matches_auto_seed_refusal(self, gate, expected_reason, monkeypatch):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
        target = None
        if gate == "target_not_se":
            target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_ROUND_ROBIN)
        elif gate == "target_no_config":
            target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
        elif gate == "target_no_seed_source":
            target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
            SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        elif gate == "target_has_matches":
            target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
            SoccerStageConfigFactory(stage=target, se_bracket_size=4)
            _seed_source_link(target, source)
            _complete_rr_source(source, n_teams=4)
            t1, t2 = [TeamFactory(league=source.league) for _ in range(2)]
            MatchFactory(stage=target, home_team=t1, away_team=t2)
        elif gate == "source_incomplete":
            target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
            SoccerStageConfigFactory(stage=target, se_bracket_size=4)
            _seed_source_link(target, source)
            _complete_rr_source(source, n_teams=4)
            MatchFactory(stage=source, status=Match.Status.SCHEDULED)
        elif gate == "under_supply":
            target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
            SoccerStageConfigFactory(stage=target, se_bracket_size=8)
            _seed_source_link(target, source)
            _complete_rr_source(source, n_teams=4)
        elif gate == "target_seed_source_other_stage":
            # Fully-configured SE target whose seed_source_stage points at
            # a different stage, not `source`. Layout:
            #   other_source (order=0, linked as target's seed source)
            #   source       (order=1, passed to get_stage_run_state)
            #   target       (order=2, next_stage from source's view)
            # Shuffle source off order=0 first so other_source can slot in
            # without colliding on the (league, order) uniqueness check.
            source.order = 1
            source.save(update_fields=["order"])
            other_source = StageFactory(league=league, order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
            target = StageFactory(league=league, order=2, stage_type=STAGE_TYPE_SINGLE_ELIM)
            SoccerStageConfigFactory(stage=target, se_bracket_size=4)
            _seed_source_link(target, other_source)
        elif gate == "target_has_pipeline_entries":
            target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
            SoccerStageConfigFactory(stage=target, se_bracket_size=4)
            _seed_source_link(target, source)
            _complete_rr_source(source, n_teams=4)
            StageEntryFactory(
                stage=target,
                team=TeamFactory(league=source.league),
                status=StageEntry.Status.ADVANCED,
            )
        elif gate == "target_frozen":
            target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
            SoccerStageConfigFactory(stage=target, se_bracket_size=4)
            _seed_source_link(target, source)
            _complete_rr_source(source, n_teams=4)
            entry = StageEntryFactory(stage=target, team=TeamFactory(league=source.league))
            entry.frozen_at = timezone.now() + datetime.timedelta(seconds=1)
            entry.save(update_fields=["frozen_at"])
        elif gate == "source_standings_unordered":
            target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
            SoccerStageConfigFactory(stage=target, se_bracket_size=4)
            _seed_source_link(target, source)
            _complete_rr_source(source, n_teams=4)
            # Monkeypatch standings.compute to return rows with bad ranks.
            from soccer import standings as _standings_mod

            orig = _standings_mod.compute

            def _bad_compute(stage, group=None):
                rows = orig(stage, group=group)
                # Scramble: reverse order so ranks are N, N-1, ..., 1
                for i, row in enumerate(reversed(rows), start=1):
                    row.rank = i
                # Return rows with ranks out of order vs their positions
                return rows

            monkeypatch.setattr(_standings_mod, "compute", _bad_compute)
        elif gate == "unordered_and_undersupplied":
            target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
            SoccerStageConfigFactory(stage=target, se_bracket_size=8)  # 8-team bracket
            _seed_source_link(target, source)
            _complete_rr_source(source, n_teams=4)  # under-supply
            from soccer import standings as _standings_mod

            orig = _standings_mod.compute

            def _bad_compute(stage, group=None):
                rows = orig(stage, group=group)
                for i, row in enumerate(reversed(rows), start=1):
                    row.rank = i
                return rows

            monkeypatch.setattr(_standings_mod, "compute", _bad_compute)

        rs = run_state.get_stage_run_state(source)
        assert rs.ineligibility_reason == expected_reason, (
            f"run_state reported {rs.ineligibility_reason!r} but test "
            f"was configured for {expected_reason!r} (gate={gate!r})"
        )
        with pytest.raises(AutoSeedError):
            auto_seed_from_source(target)

    def test_single_elim_source_seeding_preserves_parity(self, monkeypatch):
        """SE-source -> SE-target chaining is a corner case but must
        preserve the parity invariant. Prior to this test, run_state
        reported UNDER_SUPPLY because standings_overall was [] for SE
        sources, while auto_seed_from_source read the real rows and
        would accept (or fail for a different reason)."""
        league = LeagueFactory()
        # SE source: has a bracket of 4 teams, all matches completed.
        source = StageFactory(league=league, order=0, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=source, se_bracket_size=4)
        teams = [TeamFactory(league=source.league) for _ in range(4)]
        for seed, t in enumerate(teams, start=1):
            StageEntryFactory(stage=source, team=t, seed=seed)
        # One completed final match between two arbitrary teams so the
        # source has standings rows (standings.compute reads StageEntry +
        # Match rows — even on SE it returns a ranked list of entry teams).
        _played(source, teams[0], teams[1], 2, 1)
        _played(source, teams[2], teams[3], 1, 0)
        # SE target that seeds from the SE source (silly in practice, but
        # valid from the perspective of the run_state <-> auto_seed contract).
        target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        _seed_source_link(target, source)
        rs = run_state.get_stage_run_state(source)
        # Whatever reason run_state reports, auto_seed must agree.
        if rs.next_stage_eligible:
            # auto_seed must accept.
            result = auto_seed_from_source(target)
            assert len(result.entries) == 4
        else:
            # auto_seed must refuse for SOME reason — the parity only
            # requires agreement on refusal, not on the specific code.
            with pytest.raises(AutoSeedError):
                auto_seed_from_source(target)
