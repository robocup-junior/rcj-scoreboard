"""Tests for soccer.standings.compute (#21)."""

import pytest

from soccer.standings import Row


def test_row_defaults():
    """Row() is constructible with only a team; all numeric fields
    default to 0 and flag fields default to False/0."""
    sentinel_team = object()
    r = Row(team=sentinel_team)
    assert r.team is sentinel_team
    assert r.played == 0
    assert r.won == 0
    assert r.drawn == 0
    assert r.lost == 0
    assert r.goals_for == 0
    assert r.goals_against == 0
    assert r.goal_diff == 0
    assert r.points == 0
    assert r.h2h_points == 0
    assert r.h2h_goal_diff == 0
    assert r.rank == 0
    assert r.qualifies is False
    assert r.resolved_by_fallback is False


def test_row_has_slots():
    """Row uses slots=True to catch attribute typos at dev time."""
    r = Row(team=object())
    with pytest.raises(AttributeError):
        r.nonexistent_attr = 42
