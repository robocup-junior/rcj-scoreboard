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
