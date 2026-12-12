"""The Rescue Overall ranking of a league.

The Overall ranking weighs the league's parts against each other, in percent adding up to 100
(``documents.RankingSettings.overall``, set on the Ranking page): each run stage (Main
competition, ...), each Technical Challenge stage, the documents and, when the league's
interview counts toward the ranking, the interviews. Without settings the weights are
``default_weights``: 60/20/20 for Line and Maze with a Technical Challenge.

Every part is a number from 0 to 100 per team:

- a run stage counting ``mean``: the mean of the best runs normalized per group (0 to 1) x 100;
  counting ``sum``: the sum of the best runs as a share of the league's best team;
- the Technical Challenge: the raw score as a share of the stage's best raw score;
- the documents (``documents.ranking``): the weighted part; the sum of points as a share of the
  league's best team;
- the interviews (``interviews.ranking``): the team's interview score as a share of the rubric
  maximum.

A team with no run in a stage, no Technical Challenge score, no scored document or no interview
score gets 0 for that part and is incomplete, when the part has a weight.
An interview that no longer counts but keeps a weight stays a part, "not counting": 0 for every
team and never incomplete, so the weights still add up to 100 until the weight is moved.
"""

from dataclasses import dataclass, field
from decimal import Decimal

from core.models import Stage
from documents.ranking import (
    HUNDRED,
    DocumentsPart,
    documents_part,
    parse_amount,
    settings_of,
)
from documents.scoring import check_weights
from interviews.ranking import interview_counts, interview_values
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE
from rescue.models import RUN_STAGE_TYPES, RescueRankingConfig, RescueTechnicalChallengeScore
from rescue.ranking import MEAN_DEFAULT_STAGE_TYPES, compute_ranking

DOCUMENTS, INTERVIEWS = "documents", "interviews"
RUN, CHALLENGE = "run", "challenge"


@dataclass(frozen=True)
class Part:
    key: str  # "stage:<pk>", "documents" or "interviews"
    label: str
    kind: str  # run, challenge, documents or interviews
    weight: Decimal
    stage: Stage | None = None
    #: False for the interviews when the interview no longer counts but still has a weight:
    #: shown, 0 for every team, never incomplete, so the weights still add up to 100.
    counting: bool = True


@dataclass
class OverallRow:
    team: object
    #: ``{part key: 0 to 100}``
    values: dict[str, Decimal] = field(default_factory=dict)
    total: Decimal = Decimal(0)
    #: What is missing, for a part that has a weight ("no runs in Main competition").
    incomplete: list[str] = field(default_factory=list)
    rank: int | None = None
    #: Tie-breakers: the mean of the counted runs' normalized scores (0 to 1), their total time.
    run_part: Decimal = Decimal(0)
    run_time: int = 0
    #: An organizer set ``rank`` by hand (``rescue.place_overrides``): ``computed_place`` is the
    #: computed one, ``override_reason`` why (organizers only).
    overridden: bool = False
    computed_place: int | None = None
    override_reason: str = ""


@dataclass
class Overall:
    parts: list[Part]
    rows: list[OverallRow]
    documents: DocumentsPart | None


def stages_of(league) -> list[Stage]:
    """The league's Rescue stages that count in the Overall: run stages and Technical
    Challenges, in stage order."""
    return [
        stage
        for stage in league.stages.filter(league_app=RESCUE_APP_LABEL).order_by("order", "pk")
        if stage.stage_type in RUN_STAGE_TYPES
        or stage.stage_type == RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE
    ]


def stage_key(stage) -> str:
    return f"stage:{stage.pk}"


def default_weights(stages) -> dict[str, Decimal]:
    """``{part key: percent}``, the Overall weights of a league with the Rescue ``stages`` and no
    saved settings; a part not named weighs 0. Line and Maze (and their Entry leagues): the
    first run stage 60, the documents 20 and the first Technical Challenge 20, the rules'
    ranking; without a Technical Challenge stage its 20 stay with the runs (80). Simulation:
    the first run stage 80, the documents 20. Without a run stage: the documents 100."""
    runs = [s for s in stages if s.stage_type in RUN_STAGE_TYPES]
    if not runs:
        return {DOCUMENTS: HUNDRED}
    main = stage_key(runs[0])
    challenges = [s for s in stages if s.stage_type == RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE]
    if runs[0].stage_type in MEAN_DEFAULT_STAGE_TYPES and challenges:
        return {main: Decimal(60), stage_key(challenges[0]): Decimal(20), DOCUMENTS: Decimal(20)}
    return {main: Decimal(80), DOCUMENTS: Decimal(20)}


def parts_of(league, settings=None, stages=None) -> list[Part]:
    """The Overall parts of ``league`` with their weights, in display order: the stages, the
    documents, then the interviews when the league's interview counts toward the ranking or
    still has a stored weight."""
    settings = settings or settings_of(league)
    stages = stages_of(league) if stages is None else stages
    stored = settings.overall or {}
    defaults = default_weights(stages)

    def weight_of(key):
        if not stored:
            return defaults.get(key, Decimal(0))
        value = parse_amount(stored.get(key, 0), high=HUNDRED)
        return Decimal(0) if value is None else value

    parts = [
        Part(
            stage_key(stage),
            stage.name,
            RUN if stage.stage_type in RUN_STAGE_TYPES else CHALLENGE,
            weight_of(stage_key(stage)),
            stage,
        )
        for stage in stages
    ]
    parts.append(Part(DOCUMENTS, "Documents", DOCUMENTS, weight_of(DOCUMENTS)))
    counts, weight = interview_counts(league), weight_of(INTERVIEWS)
    if counts or weight > 0:
        parts.append(Part(INTERVIEWS, "Interviews", INTERVIEWS, weight, counting=counts))
    return parts


def parse_weights(parts, post):
    """``({part key: weight}, error)`` of the posted ``weight_<key>`` fields: each 0 to 100,
    together 100. An error means none is to be saved."""
    weights = {}
    for part in parts:
        value = parse_amount(post.get(f"weight_{part.key}") or "", high=HUNDRED)
        if value is None:
            return None, f"Give {part.label} a weight between 0 and 100%."
        weights[part.key] = value
    if error := check_weights(sum(weights.values(), Decimal(0))):
        return None, error
    return weights, None


def save_weights(league, post) -> str | None:
    """Save the Overall weights of ``league``; the error message, or ``None`` when saved."""
    settings = settings_of(league)
    parts = parts_of(league, settings)
    weights, error = parse_weights(parts, post)
    if error:
        return error
    settings.overall = {**settings.overall, **{key: str(value) for key, value in weights.items()}}
    settings.save()
    return None


def _share_of_best(values: dict[int, Decimal]) -> dict[int, Decimal]:
    best = max(values.values(), default=Decimal(0))
    return {k: (v / best * HUNDRED if best else Decimal(0)) for k, v in values.items()}


def stage_values(stage) -> dict[int, Decimal]:
    """``{team id: 0 to 100}`` of the teams that have a result in ``stage`` (a run stage: ranked
    runs; the Technical Challenge: a saved score). Other teams are not in the result."""
    if stage.stage_type == RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE:
        raw = dict(
            RescueTechnicalChallengeScore.objects.filter(stage=stage).values_list(
                "team_id", "score"
            )
        )
        return _share_of_best({team_id: Decimal(score) for team_id, score in raw.items()})
    config = RescueRankingConfig.objects.filter(stage=stage).first()
    rows, count_mode, _best_n = compute_ranking(stage, config=config)
    finals = {row.team.pk: row.final_score for row in rows}
    if count_mode == RescueRankingConfig.Counting.MEAN:
        return {team_id: score * HUNDRED for team_id, score in finals.items()}
    return _share_of_best(finals)


def documents_values(part: DocumentsPart) -> dict[int, Decimal]:
    """``{team id: 0 to 100}`` of the documents."""
    if part.weighted:
        return {team_id: t.value for team_id, t in part.teams.items()}
    return _share_of_best({team_id: t.value for team_id, t in part.teams.items()})


def compute_overall(league, parts=None) -> Overall:
    """The league's Overall ranking, best first; every team of the league has a row."""
    settings = settings_of(league)
    parts = parts if parts is not None else parts_of(league, settings)
    docs = documents_part(league, settings)
    values = {}
    for part in parts:
        if part.kind == DOCUMENTS:
            values[part.key] = documents_values(docs)
        elif part.kind == INTERVIEWS:
            values[part.key] = interview_values(league) if part.counting else {}
        else:
            values[part.key] = stage_values(part.stage)

    rows = []
    for team in league.teams.order_by("name"):
        row = OverallRow(team=team)
        for part in parts:
            present = (
                docs.teams[team.pk].scored
                if part.kind == DOCUMENTS
                else team.pk in values[part.key]
            )
            row.values[part.key] = (
                values[part.key].get(team.pk, Decimal(0)) if present else Decimal(0)
            )
            row.total += part.weight / HUNDRED * row.values[part.key]
            applies = (
                part.weight > 0 and part.counting and (part.kind != DOCUMENTS or docs.documents)
            )
            if not present and applies:
                row.incomplete.append(_missing(part))
        rows.append(row)
    _rank(rows, run_tiebreaks(parts))
    return Overall(parts, rows, docs)


def run_tiebreaks(parts) -> dict[int, tuple[Decimal, int]]:
    """``{team id: (run part, run time)}`` over the run stages: the mean of the normalized scores
    of the counted runs (0 to 1) and their total time in seconds, the rules' tie-breakers."""
    sums: dict[int, list] = {}
    for part in parts:
        if part.kind != RUN:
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


def _missing(part) -> str:
    if part.kind == DOCUMENTS:
        return "no scored document"
    if part.kind == INTERVIEWS:
        return "no interview score"
    if part.kind == CHALLENGE:
        return f"no {part.label} score"
    return f"no runs in {part.label}"
