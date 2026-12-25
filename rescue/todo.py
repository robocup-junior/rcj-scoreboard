"""Rescue's to-do items: setup, then runs and ranking per run stage."""

from __future__ import annotations

from dataclasses import dataclass, field

from django.db.models import Count, Min, Q

from core.models import Field, League
from core.roles import Cap
from core.setup.todo import PHASE_STAGE_STEP, TodoContext, TodoItem
from core.setup.todo_items import LeagueItems
from core.web.saved_filters import ONCE_PARAM
from inspection.team_notes import notes_to_review
from rescue.inspection_gate import KIND
from rescue.models import (
    MAP_STAGE_TYPES,
    RUN_STAGE_TYPES,
    RescueMap,
    RescueRankingConfig,
    RescueRound,
    RescueRun,
)


@dataclass
class RunStats:
    total: int = 0
    unscored_past: int = 0
    oldest_unscored: object = None
    first_start: object = None


@dataclass
class RescueData:
    fields: int
    rounds: set[int]  # stage ids with at least one round
    finished_maps: set[int]  # stage ids with a finished map
    ranking_configs: set[int]  # stage ids with ranking settings
    runs: dict[int, RunStats]
    note_reviews: list = field(default_factory=list)  # runs whose comment awaits review


def load(ctx: TodoContext) -> RescueData:
    leagues = [league for league in ctx.leagues if league.league_type == League.Type.RESCUE]
    stage_ids = [
        stage.pk
        for league in leagues
        for stage in ctx.stages_by_league.get(league.pk, [])
        if stage.league_app == "rescue"
    ]
    runs = {}
    for row in (
        RescueRun.objects.filter(stage_id__in=stage_ids)
        .values("stage_id")
        .annotate(
            total=Count("pk"),
            unscored_past=Count(
                "pk", filter=Q(status__in=RescueRun.OPEN_STATUSES, start_time__lt=ctx.now)
            ),
            oldest_unscored=Min(
                "start_time", filter=Q(status__in=RescueRun.OPEN_STATUSES, start_time__lt=ctx.now)
            ),
            first_start=Min("start_time"),
        )
        .order_by()
    ):
        runs[row["stage_id"]] = RunStats(
            row["total"], row["unscored_past"], row["oldest_unscored"], row["first_start"]
        )
    return RescueData(
        fields=Field.objects.filter(tournament=ctx.tournament, group=Field.Group.RESCUE).count(),
        rounds=set(
            RescueRound.objects.filter(stage_id__in=stage_ids).values_list("stage_id", flat=True)
        ),
        finished_maps=set(
            RescueMap.objects.filter(stage_id__in=stage_ids, is_finished=True).values_list(
                "stage_id", flat=True
            )
        ),
        ranking_configs=set(
            RescueRankingConfig.objects.filter(stage_id__in=stage_ids).values_list(
                "stage_id", flat=True
            )
        ),
        runs=runs,
        note_reviews=notes_to_review(ctx, KIND),
    )


def items(league: League, ctx: TodoContext) -> list[TodoItem]:
    data: RescueData = ctx.data["rescue"]
    stages = [
        s
        for s in ctx.stages_by_league.get(league.pk, [])
        if s.league_app == "rescue" and s.stage_type in RUN_STAGE_TYPES
    ]
    out = LeagueItems(league, stages, ctx)
    out.setup(
        0,
        "fields",
        key="tournament:rescue_fields",
        league=None,
        title="Rescue fields",
        hint=f"{data.fields} field{'s' if data.fields != 1 else ''} so far.",
        url=out.url("tournament:locations") + "?sport=rescue",
        cap=Cap.TOURNAMENT_SETTINGS,  # a host's to-do; the committee has Fields & rooms in its sidebar
        done=data.fields > 0,
    )
    out.teams()
    for stage in stages:
        stats = data.runs.get(stage.pk, RunStats())
        out.stage(
            stage.pk,
            0,
            "ranking_settings",
            title=f"Ranking settings for {stage.name}",
            hint="Defaults are used until you change them.",
            url=out.url("rescue:ranking_runs") + f"?league={league.pk}&{ONCE_PARAM}=1",
            cap=Cap.LEAGUE_CONFIGURE,
            required=False,
            due=ctx.event_start,
            done=stage.pk in data.ranking_configs,
        )
        if stage.stage_type in MAP_STAGE_TYPES:
            out.stage(
                stage.pk,
                1,
                "map",
                title=f"Finish a map for {stage.name}",
                url=out.league_url("rescue:stage_maps", pk=stage.pk),
                cap=Cap.LEAGUE_CONFIGURE,
                due=ctx.event_start,
                done=stage.pk in data.finished_maps,
            )
        runs_url = out.league_url("rescue:stage_runs", pk=stage.pk)
        out.stage(
            stage.pk,
            2,
            "schedule_runs",
            title=f"Schedule the runs of {stage.name}",
            hint="" if stage.pk in data.rounds else "Set up the rounds first.",
            url=runs_url,
            due=stats.first_start or ctx.event_start,
            done=stats.total > 0,
        )
        out.stage(
            stage.pk,
            3,
            "enter_results",
            title=f"Score the runs of {stage.name}",
            hint=(
                f"{stats.unscored_past} run(s) started without a score."
                if stats.unscored_past
                else ("" if stats.total else "Schedule the runs first.")
            ),
            url=runs_url,
            cap=Cap.RESULTS_ENTER,
            due=stats.oldest_unscored,
            done=stats.total > 0 and not stats.unscored_past,
            ready=stats.total > 0,
        )
    if stages:
        last = stages[-1]
        stats = data.runs.get(last.pk, RunStats())
        ready = stats.total > 0 and not stats.unscored_past
        out.stage(
            last.pk,
            PHASE_STAGE_STEP,  # after every stage's own items
            "final_ranking",
            title="Ranking",
            hint="Open the ranking." if ready else "When every run has a score.",
            url=out.league_url("rescue:stage_ranking", pk=last.pk),
            cap=Cap.RANKING_VIEW,
            due=ctx.now if ready else None,
            ready=ready,
        )
    for run in data.note_reviews:
        out.note_review(
            run.stage_id,
            "run_note",
            row=run.pk,
            title=f"Review the note on run {run.reference}",
            hint=f"{run.team.name}. Decide what the next judges should see.",
            url=out.league_url("rescue:stage_run_note_review", pk=run.stage_id, run_pk=run.pk),
            due=run.next_start,
        )
    return out
