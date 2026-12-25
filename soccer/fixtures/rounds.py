"""The rounds of a knockout: what the label of a match (``QF3``, ``R16:5``, ``3RD``) says."""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Round:
    code: str
    #: How many teams it starts with; the play-off of a page playoff counts as 3.
    teams: int
    #: The heading of its matches.
    title: str
    #: The round inside a sentence ("Lost in the semi-finals").
    in_words: str
    #: How important its matches are, 0 to 1 (``soccer.importance``).
    importance: float = 0.5
    #: One match of it, as the reason for that importance.
    match_name: str = ""

    @property
    def labels(self) -> list[str]:
        """The labels of its matches: ``F``, ``SF1..2``, ``QF1..4``, ``R16:1..8``."""
        if self.teams == 2:
            return [self.code]
        prefix = f"{self.code}:" if self.code.startswith("R") else self.code
        return [f"{prefix}{i}" for i in range(1, self.teams // 2 + 1)]


FINAL = Round("F", 2, "Final", "the final", 1.0, "Final")
THIRD_PLACE = Round("3RD", 2, "Third place", "the third-place match", 0.8, "Third place")
_ROUNDS = {
    r.code: r
    for r in (
        FINAL,
        THIRD_PLACE,
        Round("PO", 3, "Play-off", "the play-off"),
        Round("SF", 4, "Semi-finals", "the semi-finals", 0.8, "Semi-final"),
        Round("QF", 8, "Quarter-finals", "the quarter-finals", 0.6, "Quarter-final"),
        Round("R16", 16, "Round of 16", "the round of 16", 0.5, "Round of 16"),
    )
}
_CODE_OF_TEAMS = {2: "F", 4: "SF", 8: "QF"}
_LABEL = re.compile(r"(F|3RD|PO)|(QF|SF)\d*|(R\d+)(?::\d+)?")


def _round(code: str) -> Round:
    return _ROUNDS.get(code) or Round(
        code, int(code[1:]), f"Round of {code[1:]}", f"the round of {code[1:]}"
    )


def round_of(label: str) -> Round | None:
    """The round a match label belongs to (``QF3`` -> the quarter-finals); ``None`` for a label
    that names no round (a match numbered by an import, or a code typed by hand)."""
    found = _LABEL.fullmatch(label)
    return found and _round(found[found.lastindex])


def round_of_teams(n: int) -> Round:
    """The round ``n`` teams play: 2 the final, 4 the semi-finals, 32 the round of 32."""
    return _round(_CODE_OF_TEAMS.get(n, f"R{n}"))


def round_count(labels) -> int:
    """Rounds in a bracket from its match labels; the third-place match shares the final's."""
    return len({round_of(label) for label in labels} - {THIRD_PLACE, None})
