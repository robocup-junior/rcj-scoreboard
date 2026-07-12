"""Direct tests for the shared goals→points helper (soccer/points.py)."""

from types import SimpleNamespace

from soccer.points import points_for

SCHEME = SimpleNamespace(points_win=3, points_draw=1, points_loss=0)


def test_home_win():
    assert points_for(3, 1, SCHEME) == (3, 0)


def test_away_win():
    assert points_for(0, 2, SCHEME) == (0, 3)


def test_draw():
    assert points_for(2, 2, SCHEME) == (1, 1)


def test_custom_scheme_values_pass_through():
    scheme = SimpleNamespace(points_win=5, points_draw=2, points_loss=1)
    assert points_for(1, 0, scheme) == (5, 1)
    assert points_for(0, 0, scheme) == (2, 2)
