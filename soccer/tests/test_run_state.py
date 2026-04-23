"""Tests for the stage run-state service (#48)."""

import pytest
from django.utils import timezone

from core.models import Stage
from core.tests.factories import LeagueFactory, StageFactory, UserFactory
from soccer import run_state
from soccer.models import Match
from soccer.tests.factories import MatchFactory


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
