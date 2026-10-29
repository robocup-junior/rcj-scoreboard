"""Rescue's to-do items (#386): setup, then runs and ranking per run stage."""

from __future__ import annotations

from dataclasses import dataclass

from django.db.models import Count, Min, Q
from django.urls import reverse

from core.models import League
from core.roles import Cap
from core.todo import (
    PHASE_SETUP,
    PHASE_STAGE_STEP,
    PHASE_STAGES,
    TodoContext,
    TodoItem,
    TodoSport,
)
from rescue.documents import DocumentConfig
from rescue.models import (
    MAP_STAGE_TYPES,
    RUN_STAGE_TYPES,
    RescueField,
    RescueMap,
    RescueRankingConfig,
    RescueRound,
    RescueRun,
)

#: A run in one of these statuses past its start has not been scored.
_UNSCORED = (RescueRun.Status.PENDING, RescueRun.Status.READY, RescueRun.Status.RUNNING)


@dataclass
class RunStats:
    total: int = 0
    unscored_past: int = 0
    oldest_unscored: object = None
    first_start: object = None


@dataclass
class RescueData:
    fields: int
    rounds: int
    finished_maps: set[int]  # stage ids with a finished map
    ranking_configs: set[int]  # stage ids with ranking settings
    disclosed_rankings: set[int]  # stage ids whose standings are public
    #: ``{league_id: default_deadline or None}`` for leagues with a document setup row.
    documents: dict[int, object]
    runs: dict[int, RunStats]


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
            unscored_past=Count("pk", filter=Q(status__in=_UNSCORED, start_time__lt=ctx.now)),
            oldest_unscored=Min(
                "start_time", filter=Q(status__in=_UNSCORED, start_time__lt=ctx.now)
            ),
            first_start=Min("start_time"),
        )
        .order_by()
    ):
        runs[row["stage_id"]] = RunStats(
            row["total"], row["unscored_past"], row["oldest_unscored"], row["first_start"]
        )
    return RescueData(
        fields=RescueField.objects.filter(tournament=ctx.tournament).count(),
        rounds=RescueRound.objects.filter(tournament=ctx.tournament).count(),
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
        disclosed_rankings=set(
            RescueRankingConfig.objects.filter(stage_id__in=stage_ids, disclose=True).values_list(
                "stage_id", flat=True
            )
        ),
        documents=dict(
            DocumentConfig.objects.filter(league__in=leagues).values_list(
                "league_id", "default_deadline"
            )
        ),
        runs=runs,
    )


def items(league: League, ctx: TodoContext) -> list[TodoItem]:
    data: RescueData = ctx.data["rescue"]
    slug = ctx.tournament.slug
    league_kw = {"slug": slug, "abbrev": league.abbrev}
    stages = [s for s in ctx.stages_by_league.get(league.pk, []) if s.league_app == "rescue"]
    run_stages = [s for s in stages if s.stage_type in RUN_STAGE_TYPES]
    out: list[TodoItem] = []

    def add(**kwargs):
        out.append(ctx.item(league=kwargs.pop("league", league), **kwargs))

    add(
        key="tournament:rescue_fields",
        league=None,
        stage=None,
        phase=PHASE_SETUP,
        title="Rescue fields",
        hint=f"{data.fields} field{'s' if data.fields != 1 else ''} so far.",
        url=(
            reverse("rescue:fields", kwargs={"slug": slug})
            if Cap.LEAGUE_CONFIGURE in ctx.staff.caps(league)
            else None
        ),
        cap=Cap.LEAGUE_CONFIGURE,
        required=True,
        due=ctx.event_start,
        done=data.fields > 0,
        step="fields",
    )
    add(
        key="tournament:rescue_rounds",
        league=None,
        stage=None,
        phase=PHASE_SETUP + 1,
        title="Rescue rounds",
        hint=f"{data.rounds} round{'s' if data.rounds != 1 else ''} so far.",
        url=(
            reverse("rescue:rounds", kwargs={"slug": slug})
            if Cap.LEAGUE_CONFIGURE in ctx.staff.caps(league)
            else None
        ),
        cap=Cap.LEAGUE_CONFIGURE,
        required=True,
        due=ctx.event_start,
        done=data.rounds > 0,
        step="rounds",
    )
    team_count = ctx.team_counts.get(league.pk, 0)
    add(
        key=f"league:{league.pk}:teams",
        stage=None,
        phase=PHASE_SETUP + 2,
        title="Add the teams",
        hint=f"{team_count} team{'s' if team_count != 1 else ''} so far.",
        url=reverse("tournament:team_list", kwargs=league_kw),
        cap=Cap.LEAGUE_CONFIGURE,
        required=True,
        due=ctx.event_start,
        done=team_count > 0,
        step="teams",
    )
    deadline = data.documents.get(league.pk)
    add(
        key=f"league:{league.pk}:documents",
        stage=None,
        phase=PHASE_SETUP + 3,
        title="Team documents",
        hint=(
            "Teams hand in their documents by the deadline."
            if deadline
            else "Set a deadline for the teams' documents."
        ),
        url=reverse("rescue:document_config", kwargs=league_kw),
        cap=Cap.DOCS_CONFIGURE,
        required=True,
        due=deadline,
        done=deadline is not None and deadline < ctx.now,
        step="documents",
    )
    for index, stage in enumerate(run_stages):
        kw = {**league_kw, "pk": stage.pk}
        base = PHASE_STAGES + index * PHASE_STAGE_STEP
        stats = data.runs.get(stage.pk, RunStats())

        def stage_item(step, number, *, stage=stage, base=base, **kwargs):
            out.append(
                ctx.item(
                    key=f"league:{league.pk}:stage:{stage.pk}:{step}",
                    league=league,
                    stage=stage,
                    phase=base + number,
                    step=step,
                    **kwargs,
                )
            )

        stage_item(
            "ranking_settings",
            0,
            title=f"Ranking settings for {stage.name}",
            hint="Defaults are used until you change them.",
            url=reverse("rescue:stage", kwargs=kw),
            cap=Cap.LEAGUE_CONFIGURE,
            required=False,
            due=ctx.event_start,
            done=stage.pk in data.ranking_configs,
        )
        if stage.stage_type in MAP_STAGE_TYPES:
            stage_item(
                "map",
                1,
                title=f"Finish a map for {stage.name}",
                hint="Runs need a finished map.",
                url=reverse("rescue:stage_maps", kwargs=kw),
                cap=Cap.LEAGUE_CONFIGURE,
                required=True,
                due=ctx.event_start,
                done=stage.pk in data.finished_maps,
            )
        stage_item(
            "schedule_runs",
            2,
            title=f"Schedule the runs of {stage.name}",
            hint="",
            url=reverse("rescue:stage_schedule", kwargs=kw),
            cap=Cap.SCHEDULE_EDIT,
            required=True,
            due=stats.first_start or ctx.event_start,
            done=stats.total > 0,
        )
        stage_item(
            "enter_results",
            3,
            title=f"Score the runs of {stage.name}",
            hint=(
                f"{stats.unscored_past} run(s) started without a score."
                if stats.unscored_past
                else ("" if stats.total else "Schedule the runs first.")
            ),
            url=reverse("rescue:stage_runs", kwargs=kw),
            cap=Cap.RESULTS_ENTER,
            required=True,
            due=stats.oldest_unscored,
            done=stats.total > 0 and not stats.unscored_past,
            ready=stats.total > 0,
        )
    if run_stages:
        last = run_stages[-1]
        stats = data.runs.get(last.pk, RunStats())
        ready = stats.total > 0 and not stats.unscored_past
        out.append(
            ctx.item(
                key=f"league:{league.pk}:stage:{last.pk}:final_ranking",
                league=league,
                stage=last,
                phase=PHASE_STAGES + len(run_stages) * PHASE_STAGE_STEP,
                step="final_ranking",
                title="Ranking",
                hint="Open the ranking." if ready else "When every run has a score.",
                url=(
                    reverse("rescue:stage_ranking", kwargs={**league_kw, "pk": last.pk})
                    if last.pk in data.disclosed_rankings
                    or Cap.RANKING_VIEW_UNDISCLOSED in ctx.staff.caps(league)
                    else None
                ),
                cap=None,
                required=True,
                due=ctx.now if ready else None,
                done=False,
                ready=ready,
            )
        )
    return out


SPORT = TodoSport(load=load, items=items)
