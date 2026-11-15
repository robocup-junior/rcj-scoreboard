"""Rescue's side of inspection: runs as occasions, and the gate on a run.

``inspection.rules`` knows robots, days and occasion keys; here a rescue run becomes the
occasion ``run:<pk>`` and the clearance is asked per run for its team. Used by the judge
screens and the run overview/edit pages. A league whose inspection setup has no active point
(or ignores missing inspections) has no gate: ``run_block`` is empty.
"""

from __future__ import annotations

import datetime

from django.db.models import F
from django.utils import timezone

from core.models import tournament_tz
from inspection.models import LeagueInspection
from inspection.rules import Request, occasion_clearances
from inspection.service import (
    confirm_conditions_of,
    day_bounds,
    robots_per_team,
    tournament_today,
)
from inspection.sports import Occasion
from rescue.models import RescueRun

SPORT = "rescue"
_PREFIX = "run:"

#: A run in these statuses can still be played (and so be gated).
OPEN_STATUSES = (RescueRun.Status.PENDING, RescueRun.Status.READY, RescueRun.Status.RUNNING)


def run_occasion(run) -> str:
    """The occasion key a full inspection before ``run`` is recorded under."""
    return f"{_PREFIX}{run.pk}"


def run_pk(key: str) -> int | None:
    """The run a ``run_occasion`` key names; None for any other key."""
    if not key.startswith(_PREFIX):
        return None
    try:
        return int(key[len(_PREFIX) :])
    except ValueError:
        return None


def run_date(run, today: datetime.date) -> datetime.date:
    """The run's local date, or ``today`` when it has no start time."""
    if run.start_time is None:
        return today
    return run.start_time.astimezone(tournament_tz(run.stage.league.tournament)).date()


def run_clearances(runs, *, today=None) -> dict:
    """``{run_id: TeamClearance}`` for the runs that have a team.

    Runs need ``stage__league__tournament`` and ``team`` loaded.
    """
    runs = [r for r in runs if r.team_id]
    if not runs:
        return {}
    league_ids = {r.stage.league_id for r in runs}
    profiles = {p.league_id: p for p in LeagueInspection.objects.filter(league_id__in=league_ids)}
    todays = {}
    requests = []
    for run in runs:
        tournament = run.stage.league.tournament
        if tournament.pk not in todays:
            todays[tournament.pk] = today or tournament_today(tournament)
        requests.append(
            Request(
                run.pk,
                run.team,
                profiles.get(run.stage.league_id),
                run_date(run, todays[tournament.pk]),
                "",
                run_occasion(run),
                run.start_time,
                SPORT,
            )
        )
    return occasion_clearances(requests)


def run_blocks(runs, *, today=None) -> dict:
    """``{run_id: [TeamClearance]}`` of the still playable runs whose team has a robot that
    is not cleared (``TeamClearance.blocked`` says whether the run is refused)."""
    open_runs = [r for r in runs if r.status in OPEN_STATUSES]
    return {
        run_id: [clearance]
        for run_id, clearance in run_clearances(open_runs, today=today).items()
        if clearance.cant_play
    }


def run_block(run) -> list:
    """The ``TeamClearance`` of one run when its team has robots that are not cleared."""
    return run_blocks([run]).get(run.pk, [])


def confirm_conditions(run, condition_ids, *, user, via) -> int:
    """Mark the run's team's open conditions in ``condition_ids`` as met at this run; the
    count newly confirmed. The caller holds ``lock_tournament``."""
    return confirm_conditions_of(
        run_block(run), condition_ids, run_occasion(run), user=user, via=via
    )


def upcoming_runs(team) -> list:
    """The team's runs that can still be played, soonest first."""
    return list(
        RescueRun.objects.filter(team=team, status__in=OPEN_STATUSES)
        .select_related("stage__league__tournament")
        .order_by(F("start_time").asc(nulls_last=True), "pk")
    )


def run_number(run) -> int:
    """The 1-based place of ``run`` among its team's runs of the stage, by start time."""
    ids = list(
        RescueRun.objects.filter(stage_id=run.stage_id, team_id=run.team_id)
        .exclude(status=RescueRun.Status.CANCELLED)
        .order_by(F("start_time").asc(nulls_last=True), "pk")
        .values_list("pk", flat=True)
    )
    return ids.index(run.pk) + 1 if run.pk in ids else len(ids) + 1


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


class RescueHooks:
    """Rescue's occasions: the runs of a team (``run:<pk>``)."""

    has_before_each = True
    extra_tabs = ()

    @staticmethod
    def surplus_robots_url(league) -> str | None:
        return None

    @staticmethod
    def before_each_warning(league) -> str | None:
        tournament = league.tournament
        start, end = day_bounds(tournament_today(tournament), tournament_tz(tournament))
        count = RescueRun.objects.filter(
            stage__league=league,
            status__in=OPEN_STATUSES,
            team__isnull=False,
            start_time__gte=start,
            start_time__lt=end,
        ).count()
        if not count:
            return None
        noun = "run" if count == 1 else "runs"
        verb = "needs" if count == 1 else "will need"
        return f"{count} {noun} today {verb} a pre-run inspection."

    @staticmethod
    def _occasion(run) -> Occasion:
        label = f"run {run_number(run)}"
        if run.start_time is not None:
            tz = tournament_tz(run.stage.league.tournament)
            label += f" at {run.start_time.astimezone(tz):%H:%M}"
        return Occasion(run_occasion(run), label, run.start_time)

    def next_occasion(self, team, now: datetime.datetime | None = None) -> Occasion | None:
        now = now or timezone.now()
        for run in upcoming_runs(team):
            if run.start_time is not None and run.start_time >= now:
                return self._occasion(run)
        return None

    def occasions_today(self, team, day: datetime.date) -> list[Occasion]:
        start, end = day_bounds(day, tournament_tz(team.league.tournament))
        runs = (
            RescueRun.objects.filter(team=team, start_time__gte=start, start_time__lt=end)
            .exclude(status=RescueRun.Status.CANCELLED)
            .select_related("stage__league__tournament")
            .order_by("start_time", "pk")
        )
        return [self._occasion(run) for run in runs]

    def occasion_label(self, key: str) -> str:
        pk = run_pk(key)
        run = RescueRun.objects.filter(pk=pk).first() if pk is not None else None
        return f"run {run_number(run)}" if run is not None else ""

    def occasion_error(self, robot, setup, key: str, *, correcting: bool = False) -> str | None:
        pk = run_pk(key)
        run = RescueRun.objects.filter(pk=pk).first() if pk is not None else None
        if run is None:
            return "That run does not exist."
        return run_error(robot, setup, run, correcting=correcting)

    def occasion_starts(self, keys) -> dict[str, datetime.datetime | None]:
        pks = {pk: key for key in keys if (pk := run_pk(key)) is not None}
        return {
            pks[pk]: start
            for pk, start in RescueRun.objects.filter(pk__in=pks).values_list("pk", "start_time")
        }


def _run_takes_its_inspections(sender, instance, **kwargs):
    """A pre-run inspection belongs to its run and goes with it (each row is audit logged)."""
    from inspection.models import Inspection

    for inspection in Inspection.objects.filter(occasion=run_occasion(instance)):
        inspection.delete()


def connect_signals() -> None:
    from django.db.models.signals import pre_delete

    pre_delete.connect(
        _run_takes_its_inspections,
        sender=RescueRun,
        dispatch_uid="rescue_run_takes_its_inspections",
    )


def inspection_context(staff, league, run) -> dict:
    """Template context of the inspection panel of ``run`` (``rescue/_run_inspection_panel.html``)."""
    from core.roles import Cap

    caps = staff.caps(league)
    blocks = run_block(run)
    return {
        "inspection_blocks": blocks,
        "inspection_blocked": any(b.blocked for b in blocks),
        "can_inspect": Cap.INSPECTION_RECORD in caps,
        "can_clear_conditions": Cap.INSPECTION_OVERRIDE in caps,
        "can_confirm_conditions": bool(
            {Cap.INSPECTION_RECORD, Cap.INSPECTION_OVERRIDE} & set(caps)
        ),
    }
