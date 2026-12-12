"""Internal Rescue standings for the tournament ZIP."""

from rescue.models import (
    RUN_STAGE_TYPES,
    RescueRankingConfig,
    RescueRun,
    RescueTechnicalChallengeScore,
)
from rescue.ranking import compute_ranking
from rescue.ranking_overall import compute_overall, stages_of
from rescue.technical_challenge import compute_technical_challenge_scores

FIELDS = {
    "rescue.RescueRound": "stage name slot_minutes",
    "rescue.RescueMap": "stage name width length height duration_seconds",
    "rescue.RescueRun": "stage round team field map start_time normalization_group score raw_score time_seconds status adjustment",
    "rescue.RescueTechnicalChallengeScore": "stage team score",
    "rescue.RescueRankingConfig": "stage count_mode best_n",
    "rescue.RescuePublishing": "league score_display rerun_rule",
    "rescue.RescuePublishedRound": "stage round",
}

# These records belong to the stage but are not part of the activity log.
EXTRA_SCOPES = {
    RescueTechnicalChallengeScore: "stage__league__tournament",
    RescueRankingConfig: "stage__league__tournament",
}


def csv_files(tournament, tz):
    if not tournament.leagues.filter(league_type="rescue").exists():
        return
    runs = (
        RescueRun.objects.filter(stage__league__tournament=tournament)
        .select_related("stage__league", "team", "field", "round")
        .order_by("start_time", "pk")
    )
    yield (
        "runs.csv",
        "id league stage round start field team status score time_seconds",
        (
            (
                r.pk,
                r.stage.league.abbrev,
                r.stage.name,
                r.round.name if r.round else "",
                r.start_time.astimezone(tz).isoformat() if r.start_time else "",
                r.field.name if r.field else "",
                r.team.name if r.team else "",
                r.status,
                r.score,
                r.time_seconds,
            )
            for r in runs.iterator()
        ),
    )


def tables(league):
    overall = compute_overall(league)
    yield (
        None,
        [
            (
                "Overall ranking",
                ["Rank", "Team", "Total", "Missing"],
                [(r.rank, r.team.name, r.total, ", ".join(r.incomplete)) for r in overall.rows],
            )
        ],
    )
    for stage in stages_of(league):
        if stage.stage_type in RUN_STAGE_TYPES:
            rows, mode, best_n = compute_ranking(
                stage, config=getattr(stage, "rescue_ranking_config", None)
            )
            yield (
                stage,
                [
                    (
                        f"Best {best_n} runs · {mode}",
                        ["Rank", "Team", "Score", "Time (seconds)"],
                        [(r.rank, r.team.name, r.final_score, r.total_time_seconds) for r in rows],
                    )
                ],
            )
        else:
            scores = compute_technical_challenge_scores(stage)
            yield (
                stage,
                [
                    (
                        "Technical Challenge",
                        ["Team", "Score"],
                        [(t.name, scores[t.pk]["raw"]) for t in league.teams.order_by("name")],
                    )
                ],
            )
