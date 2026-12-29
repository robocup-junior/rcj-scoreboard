"""Internal Rescue standings for the tournament ZIP."""

from django.db.models import Q

from core.setup.tournament_export import ACCOUNT, BOOKKEEPING, PRIVATE_NOTE
from rescue import place_overrides
from rescue.judge.models import RunSignature
from rescue.models import (
    RUN_STAGE_TYPES,
    RescueLeagueConfig,
    RescueRankingConfig,
    RescueRun,
    RescueTechnicalChallengeScore,
)
from rescue.ranking import compute_ranking
from rescue.ranking_overall import compute_overall
from rescue.ranking_stages import stages_of

FIELDS = {
    "rescue.RescueLeagueConfig": "league subleague",
    "rescue.RescueRound": "stage name slot_minutes",
    "rescue.RescueMap": "stage name width length height",
    "rescue.RescueRun": "stage number code round team field map start_time normalization_group score raw_score time_seconds status adjustment",
    "rescue.RescueTechnicalChallengeScore": "stage team score",
    "rescue.RescueRankingConfig": "stage count_mode best_n",
    "rescue.RescuePublishing": "league score_display rerun_rule",
    "rescue.RescuePublishedRound": "stage round",
    "rescue.RescueOverallOverride": "league team place",
    "rescue.RunSignature": "run agrees comment",
}

# The captain's answer to the score (live rows: a withdrawn one no longer holds).
ONLY = {"rescue.RunSignature": Q(role=RunSignature.Role.CAPTAIN)}

# Left out of tournament.json on purpose; see core.setup.tournament_export._LEFT_OUT.
SIGNATURE = "personal signature"
RULES = "scoring rules and map layouts for the judge app; the run scores are exported"
LEFT_OUT = {
    "rescue.RescueRound.created_at": BOOKKEEPING,
    "rescue.RescueMap.is_finished": "map editor state",
    "rescue.RescueMap.live_victims": RULES,
    "rescue.RescueMap.dead_victims": RULES,
    "rescue.RescueMap.definition": RULES,
    "rescue.RescueMap.course_check": "on-field check of the map, with who ticked each tile",
    "rescue.RescueMap.created_at": BOOKKEEPING,
    "rescue.RescueMap.updated_at": BOOKKEEPING,
    "rescue.RescueRunCounter": "next run code allocation, not a competition result",
    "rescue.RescueRun.tournament": "the stage already identifies the tournament",
    "rescue.RescueRun.comment": PRIVATE_NOTE,
    "rescue.RunNoteReview": PRIVATE_NOTE,
    "rescue.RescueRun.judge_log": "raw judge app events behind the exported score and raw_score",
    "rescue.RescueRun.rule_version": RULES,
    "rescue.RescueRun.version": BOOKKEEPING,
    "rescue.RescueRun.created_at": BOOKKEEPING,
    "rescue.RescueRun.updated_at": BOOKKEEPING,
    "rescue.RescueTechnicalChallengeScore.updated_at": BOOKKEEPING,
    "rescue.RescueRuleSet": RULES,
    "rescue.RescueRuleSetVersion": RULES,
    "rescue.RescueTileDesign": RULES,
    "rescue.RescueStageRules": RULES,
    "rescue.RescueElementType": RULES,
    "rescue.RescueJudgeScreen": "how the judge app is laid out for a stage; not a result",
    "rescue.RescueJudgeScreenTemplate": "judge screen layouts (site library and a tournament's own templates); not a result",
    "rescue.RunSignature.role": "only the captain's answer is exported",
    "rescue.RunSignature.name": SIGNATURE,
    "rescue.RunSignature.image": SIGNATURE,
    "rescue.RunSignature.cannot_sign_reason": PRIVATE_NOTE,
    "rescue.RunSignature.score": "what the captain saw; the run's result is exported",
    "rescue.RunSignature.time_seconds": "what the captain saw; the run's result is exported",
    "rescue.RunSignature.signed_at": BOOKKEEPING,
    "rescue.RunSignature.withdrawn_at": BOOKKEEPING,
    "rescue.RunSignature.withdrawn_by": ACCOUNT,
    "rescue.RunSignature.withdrawn_reason": "only signatures that hold are exported",
    "rescue.RunPerson": ACCOUNT,
    "rescue.RescueOverallOverride.reason": PRIVATE_NOTE,
    "rescue.RescueOverallOverride.set_by": ACCOUNT,
    "rescue.RescueOverallOverride.set_at": BOOKKEEPING,
}

# These records belong to the stage but are not part of the activity log.
EXTRA_SCOPES = {
    RescueTechnicalChallengeScore: "stage__league__tournament",
    RescueRankingConfig: "stage__league__tournament",
    RescueLeagueConfig: "league__tournament",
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
        "id number code league stage round start field team status score time_seconds",
        (
            (
                r.pk,
                r.number,
                r.code,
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


def _set_by_hand(row):
    return "Organizer override" if getattr(row, "overridden", False) else ""


def tables(league, evaluation=None):
    """The staff's Rescue rankings: places set by hand are in, marked as in the soccer tables."""
    overall = place_overrides.apply(
        compute_overall(league, evaluation).rows, place_overrides.overall_overrides(league)
    )
    yield (
        None,
        [
            (
                "Overall ranking",
                ["Rank", "Team", "Total", "Missing", "Place"],
                [
                    (r.rank, r.team.name, r.total, ", ".join(r.incomplete), _set_by_hand(r))
                    for r in overall
                ],
            )
        ],
    )
    for stage in stages_of(league):
        if stage.stage_type in RUN_STAGE_TYPES:
            rows, mode, best_n = compute_ranking(
                stage, config=getattr(stage, "rescue_ranking_config", None)
            )
            rows = place_overrides.apply(rows, place_overrides.stage_overrides(stage))
            yield (
                stage,
                [
                    (
                        f"Best {best_n} runs · {mode}",
                        ["Rank", "Team", "Score", "Time (seconds)", "Place"],
                        [
                            (
                                r.rank,
                                r.team.name,
                                r.final_score,
                                r.total_time_seconds,
                                _set_by_hand(r),
                            )
                            for r in rows
                        ],
                    )
                ],
            )
        else:
            scores = dict(stage.rescue_technical_challenge_scores.values_list("team_id", "score"))
            yield (
                stage,
                [
                    (
                        "Technical Challenge",
                        ["Team", "Score"],
                        [(t.name, scores.get(t.pk)) for t in league.teams.order_by("name")],
                    )
                ],
            )
