"""Tests for soccer.standings.compute (#21)."""

import pytest

from core.tests.factories import StageEntryFactory, StageFactory, TeamFactory
from soccer.standings import Row, compute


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


@pytest.mark.django_db
def test_compute_empty_stage_returns_empty_list():
    """A stage with zero entries returns an empty list."""
    stage = StageFactory()
    assert compute(stage) == []


@pytest.mark.django_db
def test_compute_single_entry_zero_matches():
    """A stage with one entry and no matches returns a single row,
    rank=1, played=0."""
    stage = StageFactory()
    team = TeamFactory(league=stage.league)
    StageEntryFactory(stage=stage, team=team)
    rows = compute(stage)
    assert len(rows) == 1
    assert rows[0].team == team
    assert rows[0].rank == 1
    assert rows[0].played == 0
    assert rows[0].points == 0
    assert rows[0].qualifies is False  # no soccer_config -> no qualifiers
