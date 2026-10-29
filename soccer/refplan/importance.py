"""How important a match is, 0 to 1 (#382 S1).

The planner gives more referees, and more experienced ones, to the matches that matter
more. The score has two parts, both explained in words so a host can see why:

- the stage and round: a final scores 1.0, a third-place match or semi-final 0.8, a
  quarter-final 0.6, a round-of-16 match 0.5, a Swiss match 0.3 to 0.5 (later rounds
  count more) and a round-robin or group match 0.2;
- the standings, when both teams are known (round-robin, group and Swiss only): up to
  +0.3 when both teams are near the top of the table.

A pending match (a team still undecided) scores on its stage and round alone.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from soccer.fixtures.single_elim import round_bucket
from soccer.models import STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS, SoccerStageConfig

KNOCKOUT_SCORES = {"F": 1.0, "3RD": 0.8, "SF": 0.8, "QF": 0.6, "R16": 0.5}
KNOCKOUT_OTHER = 0.4
KNOCKOUT_NAMES = {
    "F": "Final",
    "3RD": "Third place",
    "SF": "Semi-final",
    "QF": "Quarter-final",
    "R16": "Round of 16",
}
SWISS_BASE, SWISS_SPAN = 0.3, 0.2
GROUP_SCORE = 0.2
STANDINGS_BONUS = 0.3


@dataclass(frozen=True)
class Importance:
    value: float
    why: str


@dataclass
class ImportanceContext:
    """Per-stage facts the score needs, loaded once and shared by every match of the stage."""

    _stage_facts: dict[int, tuple[str, int | None]] = field(default_factory=dict)
    _ranks: dict[tuple[int, int | None], dict[int, int]] = field(default_factory=dict)

    def stage_facts(self, stage) -> tuple[str, int | None]:
        """``(stage_type, total Swiss rounds or None)``."""
        if stage.pk not in self._stage_facts:
            total = (
                SoccerStageConfig.objects.filter(stage=stage)
                .values_list("swiss_rounds", flat=True)
                .first()
            )
            self._stage_facts[stage.pk] = (stage.stage_type, total)
        return self._stage_facts[stage.pk]

    def ranks(self, stage, group) -> dict[int, int]:
        """Team id -> rank in the stage (or group) table; empty before any result."""
        key = (stage.pk, group)
        if key not in self._ranks:
            from soccer import standings

            rows = standings.compute(stage, group)
            played = any(row.played for row in rows)
            self._ranks[key] = {row.team.pk: row.rank for row in rows} if played else {}
        return self._ranks[key]


def match_importance(match, ctx: ImportanceContext | None = None) -> Importance:
    """The importance of ``match`` in [0, 1], with the reason in words."""
    ctx = ctx or ImportanceContext()
    stage = match.stage
    stage_type, swiss_total = ctx.stage_facts(stage)
    if stage_type == STAGE_TYPE_SINGLE_ELIM:
        # The code is "<league>#<stage order>:<label>", and the label can hold a colon (R16:3).
        label = match.code.split(":", 1)[-1]
        bucket = round_bucket(label)
        value = KNOCKOUT_SCORES.get(bucket, KNOCKOUT_OTHER)
        return Importance(value, KNOCKOUT_NAMES.get(bucket, f"Knockout round {bucket}"))
    if stage_type == STAGE_TYPE_SWISS:
        index = match.stage_round.index if match.stage_round_id else 1
        total = max(swiss_total or 0, index)
        value = SWISS_BASE + SWISS_SPAN * index / total
        why = f"Swiss round {index} of {total}"
    else:
        value, why = GROUP_SCORE, "Group match" if match.group else "Round-robin match"
    if match.home_team_id is not None and match.away_team_id is not None:
        ranks = ctx.ranks(stage, match.group)
        home, away = ranks.get(match.home_team_id), ranks.get(match.away_team_id)
        if home is not None and away is not None:
            size = max(len(ranks), 2)
            mean = (home + away) / 2
            bonus = STANDINGS_BONUS * max(0.0, 1 - (mean - 1) / (size - 1))
            value += bonus
            if max(home, away) <= 2:
                why += " · top-2 teams"
            elif bonus:
                why += f" · ranked {home} and {away}"
    return Importance(round(min(value, 1.0), 3), why)
