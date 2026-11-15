"""Rescue's side of inspection: runs as occasions, and the gate on a run.

``inspection.occasions`` holds what every sport shares; here a rescue run becomes the
occasion ``run:<pk>`` and the clearance is asked per run for its team. Used by the judge
screens and the run overview/edit pages. A league whose inspection setup has no active point
(or ignores missing inspections) has no gate: ``KIND.block`` is empty.
"""

from __future__ import annotations

from django.db.models import F
from django.urls import reverse

from core.models import tournament_tz
from inspection.occasions import OccasionKind
from inspection.service import day_bounds, robots_per_team, tournament_today
from inspection.sports import SportDefaults
from rescue.models import RescueRun

#: A run in these statuses can still be played (and so be gated).
OPEN_STATUSES = (RescueRun.Status.PENDING, RescueRun.Status.READY, RescueRun.Status.RUNNING)


def run_labels(runs) -> dict[int, str]:
    """``{run pk: "run 2"}``: a run's place among its team's runs of the stage, by start time;
    "Line run 2" with the stage's name when the team has runs in more than one stage. Two
    queries however many runs are asked for."""
    runs = list(runs)
    mine: dict[int, dict[int, list[int]]] = {}
    for team_id, stage_id, pk in (
        RescueRun.objects.filter(team_id__in={run.team_id for run in runs})
        .exclude(status=RescueRun.Status.CANCELLED)
        .order_by(F("start_time").asc(nulls_last=True), "pk")
        .values_list("team_id", "stage_id", "pk")
    ):
        mine.setdefault(team_id, {}).setdefault(stage_id, []).append(pk)
    out = {}
    for run in runs:
        stages = mine.get(run.team_id, {})
        in_stage = stages.get(run.stage_id, [])
        number = in_stage.index(run.pk) + 1 if run.pk in in_stage else len(in_stage) + 1
        label = f"run {number}"
        if any(stage_id != run.stage_id for stage_id in stages):
            label = f"{run.stage.name} {label}"
        out[run.pk] = label
    return out


def run_label(run) -> str:
    """ "run 2" (see ``run_labels``)."""
    return run_labels([run])[run.pk]


def run_error(robot, setup, run, *, correcting=False) -> str | None:
    """Why a full inspection cannot be recorded for ``run`` (None when it can)."""
    if setup.mode != setup.Mode.EVERY_GAME:
        return "This league does not inspect before every run."
    if run.status == RescueRun.Status.CANCELLED or (
        not correcting and run.status not in OPEN_STATUSES
    ):
        return "That is not an upcoming run."
    if run.team_id != robot.team_id:
        return "That is not a run of this team."
    if robot.number > robots_per_team(setup):
        return "This robot does not play that run."
    return None


class RescueOccasions(OccasionKind):
    """Rescue's occasions: the runs of a team (``run:<pk>``)."""

    sport = "rescue"
    model = RescueRun
    noun = "run"
    noun_plural = "runs"
    start_field = "start_time"
    open_statuses = OPEN_STATUSES
    cancelled_status = RescueRun.Status.CANCELLED
    pregame_word = "pre-run"
    names_single_robot = True
    panel_id = "before-run"
    panel_title = "Before the run"
    other_link_label = "Open the team inspection page"
    # A rescue league: one robot, fixed; a missing inspection only warns.
    defaults = SportDefaults(1, "warn", robots_fixed=True)

    team_fields = ("team",)

    def entries(self, run):
        if run.team_id:
            yield (run.pk, ""), run.team, ""

    def label(self, run) -> str:
        return run_label(run)

    def labels(self, runs) -> dict[int, str]:
        return run_labels(runs)

    def code(self, run) -> str:
        return run_label(run)

    def error(self, robot, setup, run, *, correcting=False) -> str | None:
        return run_error(robot, setup, run, correcting=correcting)

    def before_each_warning(self, league) -> str | None:
        tournament = league.tournament
        start, end = day_bounds(tournament_today(tournament), tournament_tz(tournament))
        count = RescueRun.objects.filter(
            stage__league=league,
            status__in=OPEN_STATUSES,
            team__isnull=False,
            start_time__gte=start,
            start_time__lt=end,
        ).count()
        return self.warning_text(count) if count else None

    def confirm_url(self, run) -> str:
        league = run.stage.league
        return reverse(
            "rescue:stage_run_inspection_confirm",
            kwargs={
                "slug": league.tournament.slug,
                "abbrev": league.abbrev,
                "pk": run.stage_id,
                "run_pk": run.pk,
            },
        )

    def block_pill(self, block):
        if block.blocked:
            return "danger", "Cannot be judged"
        return "warn", "Not inspected"

    def robot_line(self, block, robot):
        if block.blocked:
            return block.message, "Scoring is off until that is sorted out.", "text-danger"
        return (
            block.message,
            "This league only warns, so the run can still be scored.",
            "muted",
        )

    def inspect_label(self, robot) -> str:
        return "Inspect the robot now"

    def clear_prompt(self, robot) -> str:
        return "Committee: why clear the robot?"


KIND = RescueOccasions()
