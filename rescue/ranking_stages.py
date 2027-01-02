"""What a Rescue league's stages give each team, as a number from 0 to 100: the stage parts of the
Overall ranking (``documents.graphs.overall`` builds the Overall graph from them)."""

from decimal import Decimal

from core.models import Stage
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE
from rescue.models import RUN_STAGE_TYPES, RescueRankingConfig, RescueTechnicalChallengeScore
from rescue.ranking import compute_ranking

HUNDRED = Decimal(100)


def stages_of(league, stages=None) -> list[Stage]:
    """The league's Rescue stages that count in the Overall: run stages and Technical
    Challenges, in stage order. ``stages``: every stage of the league, in any order, when the
    caller already has them (saves the query)."""
    if stages is None:
        stages = league.stages.filter(league_app=RESCUE_APP_LABEL).order_by("order", "pk")
    else:
        stages = sorted(
            (stage for stage in stages if stage.league_app == RESCUE_APP_LABEL),
            key=lambda stage: (stage.order, stage.pk),
        )
    return [
        stage
        for stage in stages
        if stage.stage_type in RUN_STAGE_TYPES
        or stage.stage_type == RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE
    ]


def stage_key(stage) -> str:
    return f"stage:{stage.pk}"


def _share_of_best(values: dict[int, Decimal]) -> dict[int, Decimal]:
    best = max(values.values(), default=Decimal(0))
    return {k: (v / best * HUNDRED if best else Decimal(0)) for k, v in values.items()}


def run_stage_ranking(stage) -> tuple:
    """``compute_ranking`` of a run stage, counted as its saved settings say."""
    config = RescueRankingConfig.objects.filter(stage=stage).first()
    return compute_ranking(stage, config=config)


def stage_values(stage, ranking=None) -> dict[int, Decimal]:
    """``{team id: 0 to 100}`` of the teams that have a result in ``stage`` (a run stage: ranked
    runs; the Technical Challenge: a saved score). Other teams are not in the result.

    A run stage counting ``mean``: the mean of the best runs normalized per group (0 to 1) x 100;
    counting ``sum``: the sum of the best runs as a share of the league's best team. The
    Technical Challenge: the raw score as a share of the stage's best raw score. ``ranking`` is
    the run stage's ``run_stage_ranking`` when the caller already has it."""
    if stage.stage_type == RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE:
        raw = dict(
            RescueTechnicalChallengeScore.objects.filter(stage=stage).values_list(
                "team_id", "score"
            )
        )
        return _share_of_best({team_id: Decimal(score) for team_id, score in raw.items()})
    rows, count_mode, _best_n = ranking or run_stage_ranking(stage)
    finals = {row.team.pk: row.final_score for row in rows}
    if count_mode == RescueRankingConfig.Counting.MEAN:
        return {team_id: score * HUNDRED for team_id, score in finals.items()}
    return _share_of_best(finals)
