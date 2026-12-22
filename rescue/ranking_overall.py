"""The Rescue Overall ranking of a league.

The totals come from the league's scoring graph (``documents.graphs.overall``): its parts (each run
stage, each Technical Challenge stage, each counting document and interview) are wired and
weighted there. This module orders the teams: by total, then the rules' tie-breakers. A team the
graph flags incomplete (no runs in a stage, no Technical Challenge score, no scored document or
interview score, for a part that counts) or with a total of 0 has no rank. While the graph's score is
undefined (nothing wired into its Score node) no team has a total or a rank: the teams are listed by
name.
"""

from dataclasses import dataclass, field
from decimal import Decimal

from documents.graphs import overall
from rescue.models import RescueRankingConfig
from rescue.ranking import compute_ranking


@dataclass
class OverallRow:
    team: object
    #: ``{part key: the team's value in the part}``: 0 to 100, a document's points.
    values: dict = field(default_factory=dict)
    #: ``None`` while the league's score is undefined (``Overall.defined``).
    total: Decimal | None = Decimal(0)
    #: What is missing in a part that counts ("no runs in Main competition").
    incomplete: list[str] = field(default_factory=list)
    rank: int | None = None
    #: Tie-breakers: the mean of the counted runs' normalized scores (0 to 1), their total time.
    run_part: Decimal = Decimal(0)
    run_time: int = 0
    # Only staff views apply overrides. Publishing uses the computed rank.
    overridden: bool = False
    computed_place: int | None = None
    override_reason: str = ""


@dataclass
class Overall:
    parts: list
    rows: list[OverallRow]
    #: Whether the league's graph works out a score; else every total is ``None``, no team has a
    #: rank, and ``error`` may say why.
    defined: bool = True
    error: str = ""


def compute_overall(league) -> Overall:
    """The league's Overall ranking, best first; every team of the league has a row. A part's
    value is the stage's score (0 to 100) or the points of a document or interview."""
    result = overall.evaluate(league)
    values = {
        part.key: result.points(part.key) if part.judged else result.values.scores[part.key]
        for part in result.parts
    }
    rows = [
        OverallRow(
            team=team,
            values={
                key: overall.decimal_of((found or {}).get(team.pk)) for key, found in values.items()
            },
            total=result.totals[team.pk],
            incomplete=result.incomplete[team.pk],
        )
        for team in league.teams.order_by("name")
    ]
    if not result.defined:
        rows.sort(key=lambda r: r.team.name.lower())
        return Overall(result.parts, rows, False, result.error)
    _rank(rows, run_tiebreaks(result.parts))
    return Overall(result.parts, rows)


def run_tiebreaks(parts) -> dict[int, tuple[Decimal, int]]:
    """``{team id: (run part, run time)}`` over the run stages: the mean of the normalized scores
    of the counted runs (0 to 1) and their total time in seconds, the rules' tie-breakers."""
    sums: dict[int, list] = {}
    for part in parts:
        if part.kind != overall.RUN:
            continue
        config = RescueRankingConfig.objects.filter(stage=part.stage).first()
        for row in compute_ranking(part.stage, config=config)[0]:
            counted = [g.normalized_score for g in row.games if g.used]
            entry = sums.setdefault(row.team.pk, [Decimal(0), 0, 0])
            entry[0] += sum(counted, Decimal(0))
            entry[1] += len(counted)
            entry[2] += row.total_time_seconds
    return {
        pk: (total / count if count else Decimal(0), seconds)
        for pk, (total, count, seconds) in sums.items()
    }


def _rank(rows, tiebreaks) -> None:
    """Order ``rows`` and set ``rank`` and the tie-breakers. A team that is incomplete or has a
    total of 0 gets no rank (``None``) and is listed after the ranked teams, by total then name.
    Ranked teams are ordered by total, then the higher run part, then the shorter run time; they
    share a rank only on a full tie."""
    for row in rows:
        row.run_part, row.run_time = tiebreaks.get(row.team.pk, (Decimal(0), 0))
    ranked = [r for r in rows if not r.incomplete and r.total > 0]
    unranked = [r for r in rows if r.incomplete or r.total <= 0]
    ranked.sort(key=lambda r: (-r.total, -r.run_part, r.run_time, r.team.name.lower()))
    unranked.sort(key=lambda r: (-r.total, r.team.name.lower()))
    rank, previous = 0, None
    for index, row in enumerate(ranked, start=1):
        key = (row.total, row.run_part, row.run_time)
        if key != previous:
            rank, previous = index, key
        row.rank = rank
    for row in unranked:
        row.rank = None
    rows[:] = ranked + unranked
