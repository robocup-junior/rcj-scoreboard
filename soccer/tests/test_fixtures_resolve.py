"""Tests for the placeholder resolution service (#24)."""

import pytest

from core.tests.factories import StageFactory
from soccer.fixtures.resolve import _winner_loser
from soccer.models import Match
from soccer.tests.factories import MatchFactory


def _make_match(
    status,
    *,
    home_goals=None,
    away_goals=None,
    home_points=None,
    away_points=None,
    is_bye=False,
    stage=None,
):
    """Build a Match in the requested terminal shape without
    tripping save() validation. For non-scheduled cases we use a
    bulk .update() to bypass invariant checks that are not under
    test here (the helper under test is what we want to stress)."""
    stage = stage or StageFactory()
    match = MatchFactory(stage=stage)
    if is_bye:
        match.is_bye = True
        match.away_team = None
        match.home_goals = 10
        match.away_goals = 0
        match.status = Match.Status.COMPLETED
        match.save()
        return match
    if status == Match.Status.SCHEDULED:
        return match
    Match.objects.filter(pk=match.pk).update(
        status=status,
        home_goals=home_goals,
        away_goals=away_goals,
        home_points=home_points,
        away_points=away_points,
    )
    match.refresh_from_db()
    return match


class TestResolverPublicSurface:
    def test_importable_from_soccer_fixtures(self):
        from soccer.fixtures import resolve_downstream_placeholders  # noqa: F401

    def test_is_callable(self):
        from soccer.fixtures import resolve_downstream_placeholders

        assert callable(resolve_downstream_placeholders)


@pytest.mark.django_db
class TestWinnerLoser:
    """Pure helper; see spec §9.1 table."""

    def test_scheduled_returns_none_none(self):
        m = _make_match(Match.Status.SCHEDULED)
        assert _winner_loser(m) == (None, None)

    def test_cancelled_returns_none_none(self):
        m = _make_match(Match.Status.CANCELLED)
        assert _winner_loser(m) == (None, None)

    def test_completed_home_wins(self):
        m = _make_match(
            Match.Status.COMPLETED,
            home_goals=3,
            away_goals=1,
            home_points=3,
            away_points=0,
        )
        winner, loser = _winner_loser(m)
        assert (winner, loser) == (m.home_team, m.away_team)

    def test_completed_away_wins(self):
        m = _make_match(
            Match.Status.COMPLETED,
            home_goals=1,
            away_goals=3,
            home_points=0,
            away_points=3,
        )
        winner, loser = _winner_loser(m)
        assert (winner, loser) == (m.away_team, m.home_team)

    def test_completed_draw_returns_none_none_defensively(self):
        m = _make_match(
            Match.Status.COMPLETED,
            home_goals=2,
            away_goals=2,
            home_points=1,
            away_points=1,
        )
        assert _winner_loser(m) == (None, None)

    def test_forfeited_home_awarded(self):
        m = _make_match(
            Match.Status.FORFEITED,
            home_goals=None,
            away_goals=None,
            home_points=3,
            away_points=0,
        )
        winner, loser = _winner_loser(m)
        assert (winner, loser) == (m.home_team, m.away_team)

    def test_forfeited_away_awarded(self):
        m = _make_match(
            Match.Status.FORFEITED,
            home_goals=None,
            away_goals=None,
            home_points=0,
            away_points=3,
        )
        winner, loser = _winner_loser(m)
        assert (winner, loser) == (m.away_team, m.home_team)

    def test_withdrawn_forfeit_home_present(self):
        m = _make_match(
            Match.Status.WITHDRAWN_FORFEIT,
            home_goals=0,
            away_goals=0,
            home_points=3,
            away_points=0,
        )
        winner, loser = _winner_loser(m)
        assert (winner, loser) == (m.home_team, m.away_team)

    def test_completed_with_null_goals_returns_none_none(self):
        """Defensive branch: a bulk-update path could skip the
        completed-goals-required invariant and land here. Helper
        returns (None, None) rather than crashing on the None > None
        comparison."""
        m = _make_match(
            Match.Status.COMPLETED,
            home_goals=None,
            away_goals=None,
            home_points=None,
            away_points=None,
        )
        assert _winner_loser(m) == (None, None)

    def test_forfeited_tied_points_returns_none_none(self):
        """Defensive branch: validated forfeit rows cannot have
        equal points, but a bulk-update path could. Helper returns
        (None, None) rather than silently awarding a side."""
        m = _make_match(
            Match.Status.FORFEITED,
            home_goals=None,
            away_goals=None,
            home_points=0,
            away_points=0,
        )
        assert _winner_loser(m) == (None, None)

    def test_bye_returns_home_and_none(self):
        m = _make_match(None, is_bye=True)
        winner, loser = _winner_loser(m)
        assert (winner, loser) == (m.home_team, None)
