"""Buchholz: the points of a team's opponents so far, added up.

One of the league's optional tiebreak criteria (``core.models.league.TIEBREAK_CRITERIA``).
Where this scoreboard has no rule of its own, the unplayed cases follow FIDE's tie-break
regulations (Handbook C.07, articles 8.1, 15 and 16):

- An opponent counts with the points it has in the stage's table, once per match.
- A bye counts as an opponent with the team's own points (16.4).
- A forfeit counts as a match against the scheduled opponent, for both teams. The table and
  head-to-head already count it so, and FIDE does the same in a round robin (15.2).
- A withdrawn opponent counts with the points it has. In a Swiss stage it also gets a draw
  for every round played after its last match, for its opponents' Buchholz only (16.3.2).
"""

from collections.abc import Collection, Iterable

#: ``(home, away, round, forfeit)``: team ids, ``away`` is ``None`` for a bye, ``round`` is the
#: Swiss round index or ``None`` where the stage has no rounds.
Game = tuple[int, int | None, int | None, bool]

#: ``False``: a forfeit counts the scheduled opponent, like a played match. ``True``: it counts
#: for each of the two teams as a bye does, with the team's own points (FIDE 16.4).
FORFEIT_AS_BYE = False


def buchholz(
    points: dict[int, int],
    games: Iterable[Game],
    *,
    withdrawn: Collection[int] = (),
    points_draw: int = 1,
) -> dict[int, int]:
    """``{team: Buchholz}`` for every team in ``points`` from the reported ``games``."""
    games = list(games)
    counted = dict(points)
    # A bye is reported the moment its round is paired, so it does not make a round "played".
    rounds = {rnd for _, away, rnd, _ in games if away is not None and rnd is not None}
    for team in withdrawn:
        if team in counted and rounds:
            last = max(
                (rnd for *pair, rnd, _ in games if rnd is not None and team in pair), default=0
            )
            counted[team] += points_draw * sum(rnd > last for rnd in rounds)
    totals = dict.fromkeys(points, 0)
    for home, away, _, forfeit in games:
        if away is None or (forfeit and FORFEIT_AS_BYE):
            for team in (home, away):
                if team in totals:
                    totals[team] += points[team]
            continue
        if home in totals:
            totals[home] += counted.get(away, 0)
        if away in totals:
            totals[away] += counted.get(home, 0)
    return totals
