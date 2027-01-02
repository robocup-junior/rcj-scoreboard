"""Rescue's to-do items (#386): setup, then runs and ranking per run stage."""

from __future__ import annotations

from dataclasses import dataclass, field

from django.db.models import Count, Min, Q
from django.urls import reverse

from core.models import Field, League
from core.roles import Cap
from core.setup.todo import (
    PHASE_SETUP,
    PHASE_STAGE_STEP,
    PHASE_STAGES,
    TodoContext,
    TodoItem,
    TodoSport,
)
from core.setup.todo_rules import RESCUE, TodoKind
from rescue import run_todos
from rescue.models import (
    MAP_STAGE_TYPES,
    RUN_STAGE_TYPES,
    RescueMap,
    RescueRankingConfig,
    RescueRound,
    RescueRun,
)
from rescue.publishing import overall_published
from rescue.team_notes import pending_reviews

KINDS = (
    TodoKind("fields", "Add the Rescue fields", RESCUE, whole=True, due="the first day"),
    TodoKind(
        "ranking_settings", "Check the ranking settings of a stage", RESCUE, due="the first day"
    ),
    TodoKind("map", "Finish a map", RESCUE, due="the first day"),
    TodoKind("schedule_runs", "Schedule the runs of a stage", RESCUE, due="the first run"),
    TodoKind(
        "final_ranking",
        "Publish the Overall ranking of a league",
        RESCUE,
        help="When every run has a score.",
    ),
    TodoKind("run_note", "Review the note on a run", RESCUE, due="the team's next run"),
)


@dataclass
class RunStats:
    total: int = 0
    with_team: int = 0
    unscored: int = 0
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
    problems: run_todos.RunData = field(default_factory=run_todos.RunData)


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
            with_team=Count("pk", filter=Q(team__isnull=False)),
            unscored=Count("pk", filter=Q(status__in=RescueRun.OPEN_STATUSES, team__isnull=False)),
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
        stage_id = row.pop("stage_id")
        runs[stage_id] = RunStats(**row)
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
        note_reviews=(
            pending_reviews(ctx.tournament)
            if ctx.setup
            and not ctx.tournament.is_archived
            and (ctx.staff is None or Cap.RESULTS_CORRECT in ctx.staff.caps(sport="rescue"))
            else []
        ),
        # Never a stage's next step, so pages that only pick one skip them.
        problems=run_todos.load(ctx, leagues) if ctx.setup else run_todos.RunData(),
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
        url=reverse("tournament:locations", kwargs={"slug": slug}) + "?sport=rescue",
        cap=Cap.TOURNAMENT_SETTINGS,  # a host's to-do; the committee has Fields & rooms in its sidebar
        cap_sport="rescue",
        required=True,
        due=ctx.event_start,
        done=data.fields > 0,
        step="fields",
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
            # The settings are on the Runs tab of the Ranking page, in the league's card.
            url=reverse("rescue:ranking_runs", kwargs={"slug": league_kw["slug"]})
            + f"?league={league.pk}&once=1",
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
            hint="" if stage.pk in data.rounds else "Set up the rounds first.",
            url=reverse("rescue:stage_runs", kwargs=kw),
            cap=Cap.SCHEDULE_EDIT,
            required=True,
            due=stats.first_start or ctx.event_start,
            done=stats.total > 0,
        )
        stage_item(
            "enter_results",
            3,
            since=stats.oldest_unscored,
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
        stats = [data.runs.get(stage.pk, RunStats()) for stage in run_stages]
        # A stage nobody uses and a spare run without a team hold nothing up.
        ready = any(s.with_team for s in stats) and not any(s.unscored for s in stats)
        published = overall_published(league)
        out.append(
            ctx.item(
                key=f"league:{league.pk}:stage:{last.pk}:publish_overall",
                league=league,
                stage=last,
                phase=PHASE_STAGES + len(run_stages) * PHASE_STAGE_STEP,
                step="final_ranking",
                title="Publish the Overall ranking",
                hint=(
                    "Everybody sees it on the league's page."
                    if published
                    else "Every run has a score. Check the ranking, then publish it."
                    if ready
                    else "When every run has a score."
                ),
                url=reverse("rescue:ranking_overall", kwargs={"slug": slug})
                + f"?league={league.pk}&once=1",
                cap=Cap.LEAGUE_CONFIGURE,
                required=True,
                due=ctx.now if ready else None,
                done=published,
                ready=ready,
                waits_for="every run has a score",
            )
        )
    for run in data.note_reviews:
        if run.stage.league_id != league.pk:
            continue
        add(
            key=f"league:{league.pk}:run_note:{run.pk}",
            stage=run.stage,
            phase=PHASE_STAGES,
            step="run_note",
            title=f"Review the note on run {run.reference}",
            hint=f"{run.team.name}. Decide what the next judges should see.",
            url=reverse(
                "rescue:stage_run_note_review",
                kwargs={**league_kw, "pk": run.stage_id, "run_pk": run.pk},
            ),
            cap=Cap.RESULTS_CORRECT,
            required=True,
            requires_confirmation=True,
            during_event=True,
            due=run.next_start,
            done=False,
        )
    return out + run_todos.items(league, ctx, data.problems)


SPORT = TodoSport(load=load, items=items)
