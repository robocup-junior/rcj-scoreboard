"""What a Rescue league's stages give each team, as a number from 0 to 100: the stage parts of the
Overall ranking (``documents.graphs.overall`` builds the Overall graph from them)."""

from decimal import Decimal

from core.models import Stage
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE
from rescue.models import RUN_STAGE_TYPES, RescueTechnicalChallengeScore
from rescue.ranking import Ranking, compute_ranking

HUNDRED = Decimal(100)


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


def _share_of_best(values: dict[int, Decimal]) -> dict[int, Decimal]:
    best = max(values.values(), default=Decimal(0))
    return {k: (v / best * HUNDRED if best else Decimal(0)) for k, v in values.items()}


def technical_challenge_scores(stage) -> dict[int, Decimal]:
    """``{team id: score}`` as entered; a team with no score yet is not in it."""
    return dict(
        RescueTechnicalChallengeScore.objects.filter(stage=stage).values_list("team_id", "score")
    )


def stage_values(stage, ranking: Ranking | None = None) -> dict[int, Decimal]:
    """``{team id: 0 to 100}`` of the teams that have a result in ``stage`` (a run stage: ranked
    runs; the Technical Challenge: a saved score). Other teams are not in the result.

    A run stage counting ``mean``: the mean of the best runs normalized per group (0 to 1) x 100;
    counting ``sum``: the sum of the best runs as a share of the league's best team. The
    Technical Challenge: the raw score as a share of the stage's best raw score. ``ranking``: the
    run stage's ``compute_ranking``, when the caller has it."""
    if stage.stage_type == RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE:
        return _share_of_best(technical_challenge_scores(stage))
    ranking = ranking or compute_ranking(stage)
    finals = {row.team.pk: row.final_score for row in ranking.rows}
    if ranking.config.mean:
        return {team_id: score * HUNDRED for team_id, score in finals.items()}
    return _share_of_best(finals)
