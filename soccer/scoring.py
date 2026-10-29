"""Actual vs counted score (#433).

Results store the actual goals. The league's goal-difference cap only decides what a game
counts for in the standings: the winner's tally is cut back so the margin is at most the
cap (15:3 with cap 10 counts as 13:3). Byes and forfeits have a fixed score and are never cut.
"""

from __future__ import annotations

SEPARATOR = "\N{EN DASH}"
CAP_RULE = (
    "Rules: a game counts for at most {cap} goals of difference; a bigger win is rounded down."
)


def counted_goals(home: int, away: int, cap: int | None) -> tuple[int, int]:
    """``(home, away)`` as the standings count them: the winner's margin is limited to ``cap``."""
    if cap is None:
        return home, away
    if home - away > cap:
        return away + cap, away
    if away - home > cap:
        return home, home + cap
    return home, away


def is_capped(home: int, away: int, cap: int | None) -> bool:
    return cap is not None and counted_goals(home, away, cap) != (home, away)


def at_cap(home: int, away: int, cap: int | None) -> bool:
    """The margin equals the cap exactly: the shape of a score someone already cut by hand."""
    return cap is not None and abs(home - away) == cap


def match_counted_goals(match, cap: int | None):
    """Counted ``(home, away)`` of a played game, or ``None`` if it has no goals or is exempt."""
    if match.is_bye or match.home_goals is None or match.away_goals is None:
        return None
    if match.status != match.Status.COMPLETED:  # forfeits: fixed score
        return None
    return counted_goals(match.home_goals, match.away_goals, cap)


def result_text(match, cap: int | None, *, separator: str = SEPARATOR) -> str:
    """``15-3 (counts as 13-3)`` when the cap cut the game down, else ``15-3``; ``""`` if none."""
    if match.home_goals is None or match.away_goals is None:
        return ""
    actual = f"{match.home_goals}{separator}{match.away_goals}"
    counted = match_counted_goals(match, cap)
    if counted is None or counted == (match.home_goals, match.away_goals):
        return actual
    return f"{actual} (counts as {counted[0]}{separator}{counted[1]})"


def cap_rule_text(cap: int | None) -> str:
    return CAP_RULE.format(cap=cap) if cap is not None else ""


def result_warnings(scheme, home: int, away: int, home_points=None, away_points=None):
    """Confirmations a hand-entered result needs before saving, as ``[{code, message}]``.

    ``points_mismatch``: the points entered are not what the score implies (an awarded result
    or a separately entered import). ``at_cap``: the margin is exactly the cap, which is what
    a referee's already-reduced score looks like. Both are confirm-and-continue, never errors.
    """
    from soccer.models import Match

    warnings = []
    if home_points is not None and away_points is not None:
        expected = Match.auto_points_for(home, away, scheme)
        if (home_points, away_points) != expected:
            who = (
                f"normally gives {expected[0]} point(s) to each team"
                if expected[0] == expected[1]
                else f"normally gives {expected[0]}:{expected[1]} points (home:away)"
            )
            warnings.append(
                {
                    "code": "points_mismatch",
                    "message": (
                        f"{home}:{away} {who}; you entered {home_points}:{away_points}. "
                        "Save anyway?"
                    ),
                }
            )
    if at_cap(home, away, scheme.goal_diff_cap):
        warnings.append(
            {
                "code": "at_cap",
                "message": (
                    f"Did this game really end {home}:{away}? The system reduces scores "
                    "automatically, so please enter the actual number of goals. "
                    f"(The goal difference is exactly the cap of {scheme.goal_diff_cap}.)"
                ),
            }
        )
    return warnings


def unconfirmed(warnings, confirmed) -> list[dict]:
    """The warnings whose ``code`` is not in ``confirmed``."""
    confirmed = set(confirmed or ())
    return [w for w in warnings if w["code"] not in confirmed]
