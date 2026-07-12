"""Shared goals→points derivation.

Single home for the win/draw/loss point formula so a scoring-rule
change happens in one place. Deliberately free of Django imports:
the CatiGoal planner (``soccer/catigoal/planner.py``) is pure and
must be able to use it without touching the ORM.
"""


def points_for(home_goals, away_goals, scheme):
    """Return ``(home_points, away_points)`` from a goal comparison.

    ``scheme`` is anything exposing ``points_win`` / ``points_draw`` /
    ``points_loss`` — a ``League.scoring()`` result, a ``Tournament``,
    or CatiGoal ``ImportParams``.
    """
    if home_goals > away_goals:
        return (scheme.points_win, scheme.points_loss)
    if home_goals < away_goals:
        return (scheme.points_loss, scheme.points_win)
    return (scheme.points_draw, scheme.points_draw)
