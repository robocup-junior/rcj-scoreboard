"""Standings computation (#21).

Pure Python; reads StageEntry (SSOT) and scored Match rows and returns
a totally-ordered list of Row objects per spec §8.

No views. No caching. HTML (#30) and API (#34) callers live elsewhere.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.models import Team


@dataclass(slots=True)
class Row:
    """One team's row in the standings table.

    Numeric fields are folded in the main pass; ``h2h_points`` /
    ``h2h_goal_diff`` are populated only when the row was involved in
    a (Points, GD) tie. ``rank``, ``qualifies``, and
    ``resolved_by_fallback`` are set after sorting.
    """

    team: Team
    played: int = 0
    won: int = 0
    drawn: int = 0
    lost: int = 0
    goals_for: int = 0
    goals_against: int = 0
    goal_diff: int = 0
    points: int = 0
    h2h_points: int = 0
    h2h_goal_diff: int = 0
    rank: int = 0
    qualifies: bool = False
    resolved_by_fallback: bool = False
