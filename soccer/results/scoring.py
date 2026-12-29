"""Actual vs counted score (#433).

Results store the actual goals. The league's goal-difference cap only decides what a game
counts for in the standings: the winner's tally is cut back so the margin is at most the
cap (15:3 with cap 10 counts as 13:3). Byes and forfeits have a fixed score and are never cut.
"""

from __future__ import annotations

from django.utils.translation import gettext as _

SEPARATOR = "\N{EN DASH}"


def counted_goals(home: int, away: int, cap: int | None) -> tuple[int, int]:
    """``(home, away)`` as the standings count them: the winner's margin is limited to ``cap``."""
    if cap is None:
        return home, away
    if home - away > cap:
        return away + cap, away
    if away - home > cap:
        return home, home + cap
    return home, away


def tiebreak_phrase(league) -> str:
    """The league's own tiebreak order in words: "points, goal difference, then head-to-head"."""
    from core.models import TIEBREAK_CRITERIA

    criteria = [TIEBREAK_CRITERIA[key] for key in league.scoring().tiebreak_order]
    names = [_("points"), *(_(name) for name in criteria)]
    if len(names) == 1:
        return names[0]
    return _("%(criteria)s, then %(last)s") % {
        "criteria": ", ".join(names[:-1]),
        "last": names[-1],
    }


def counted_note_context(cap: int | None, league=None) -> dict:
    """Template context for the standings footnotes (``_cap_note.html``).

    The counted-goals note is empty without a cap; the tiebreak note follows ``league``'s own
    configured order (W-33), so the footnote and the "tie" chip name the rules that were used.
    """
    ctx = {"goal_diff_cap": None, "cap_example": "", "tie_phrase": ""}
    if cap is not None:
        example = _("%(score)s counts as %(counted)s") % {
            "score": f"{cap + 5}:3",
            "counted": f"{cap + 3}:3",
        }
        ctx.update(goal_diff_cap=cap, cap_example=example)
    if league is not None and league.league_type == "soccer":
        ctx["tie_phrase"] = tiebreak_phrase(league)
    return ctx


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


def capped_goals(match, cap: int | None):
    """Counted ``(home, away)`` when the cap cut the game down, else ``None``."""
    counted = match_counted_goals(match, cap)
    if counted is None or counted == (match.home_goals, match.away_goals):
        return None
    return counted


def cap_rule_text(cap: int) -> str:
    """The cap rule in words: the tooltip of a "counts as" score (#433)."""
    return _(
        "The league counts at most %(cap)s goals of difference per match in the standings, "
        "so a bigger win counts as a smaller one there. The actual score is kept."
    ) % {"cap": cap}


def result_text(match, cap: int | None, *, separator: str = SEPARATOR) -> str:
    """``15-3 (counts as 13-3)`` when the cap cut the game down, else ``15-3``; ``""`` if none."""
    if match.home_goals is None or match.away_goals is None:
        return ""
    actual = f"{match.home_goals}{separator}{match.away_goals}"
    counted = capped_goals(match, cap)
    if counted is None:
        return actual
    return _("%(score)s (counts as %(counted)s)") % {
        "score": actual,
        "counted": f"{counted[0]}{separator}{counted[1]}",
    }


def result_rule(match, cap: int | None) -> str:
    """:func:`cap_rule_text` when :func:`result_text` reads "counts as", else ``""``."""
    return cap_rule_text(cap) if capped_goals(match, cap) is not None else ""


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
            text = (
                _(
                    "%(home)s:%(away)s normally gives %(points)s point(s) to each team; you "
                    "entered %(home_points)s:%(away_points)s. Save anyway?"
                )
                if expected[0] == expected[1]
                else _(
                    "%(home)s:%(away)s normally gives %(points)s:%(other_points)s points "
                    "(home:away); you entered %(home_points)s:%(away_points)s. Save anyway?"
                )
            )
            warnings.append(
                {
                    "code": "points_mismatch",
                    "message": text
                    % {
                        "home": home,
                        "away": away,
                        "points": expected[0],
                        "other_points": expected[1],
                        "home_points": home_points,
                        "away_points": away_points,
                    },
                }
            )
    if at_cap(home, away, scheme.goal_diff_cap):
        warnings.append(
            {
                "code": "at_cap",
                "message": _(
                    "%(home)s:%(away)s is exactly the %(cap)s-goal cap. "
                    "Some people enter a score already cut to the cap. If the match really "
                    "ended %(home)s:%(away)s, save it as it is: the actual score is kept and "
                    "only the standings count it as capped."
                )
                % {"home": home, "away": away, "cap": scheme.goal_diff_cap},
            }
        )
    return warnings


def unconfirmed(warnings, confirmed) -> list[dict]:
    """The warnings whose ``code`` is not in ``confirmed``."""
    confirmed = set(confirmed or ())
    return [w for w in warnings if w["code"] not in confirmed]
