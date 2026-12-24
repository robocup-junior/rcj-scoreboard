"""A Rescue judge's own runs, for the "Rescue runs" tab of My schedule (spec D113, #296): the runs
they sit on through :class:`~rescue.models.RunPerson`, by time, each with its status pill and the
action that opens the judge pages."""

from __future__ import annotations

from dataclasses import dataclass

from django.db.models import F
from django.urls import reverse

from core.models import Stage
from core.people.service import JUDGE
from rescue import run_writes
from rescue.judge.models import RunSignature
from rescue.models import RescueRun

#: The tab's filter: the runs still to judge, the finished ones, or both.
SHOWS = {"todo": "To do", "done": "Done", "all": "All"}
DEFAULT_SHOW = "todo"


@dataclass(frozen=True)
class RunRow:
    run: RescueRun
    #: The status pill's words and tone (``pill <tone>``).
    pill: str
    tone: str
    #: ``Score``, ``Continue`` or ``View``, and where it goes.
    action: str
    url: str
    done: bool
    #: The captain disagreed when signing (the run page says Disputed).
    disputed: bool

    @property
    def locked(self) -> bool:
        return run_writes.judge_locked(self.run)


def judge_url(run: RescueRun, page: str = "start") -> str:
    """The address of ``page`` (``start``, ``scoring`` or ``review``) of ``run``'s judge screen; a
    Simulation run has its typed score page only."""
    kwargs = {
        "slug": run.stage.league.tournament.slug,
        "abbrev": run.stage.league.abbrev,
        "pk": run.stage_id,
        "run_pk": run.pk,
    }
    name = (
        "stage_run_judge_simulation"
        if run.stage.stage_type == "simulation"
        else f"stage_run_judge_{page}"
    )
    return reverse(f"rescue:{name}", kwargs=kwargs)


def runs_of(user, tournament, *, editable_leagues=frozenset()) -> list[RunRow]:
    """``user``'s runs in ``tournament`` as a judge, by start time (unscheduled last).

    Whoever may edit a league's schedule (``editable_leagues``: league ids) sees its runs as the
    schedule pages show them. Anyone else gets what the public sees: a run with a time, in a stage
    that is not a draft (as the calendar feed does)."""
    runs = list(
        RescueRun.objects.filter(tournament=tournament, people__user=user, people__role=JUDGE)
        .select_related("stage__league__tournament", "team", "field", "map", "round")
        .order_by(F("start_time").asc(nulls_last=True), "pk")
    )
    runs = [
        r
        for r in runs
        if r.stage.league_id in editable_leagues
        or (r.start_time is not None and r.stage.status != Stage.Status.DRAFT)
    ]
    disputed = set(
        RunSignature.objects.filter(
            run__in=runs, role=RunSignature.Role.CAPTAIN, agrees=False
        ).values_list("run_id", flat=True)
    )
    rows, next_up = [], None
    for run in runs:
        if next_up is None and run.status == RescueRun.Status.PENDING:
            next_up = run.pk
        rows.append(_row(run, run.pk == next_up, run.pk in disputed))
    return rows


def _row(run: RescueRun, next_up: bool, disputed: bool) -> RunRow:
    status = RescueRun.Status
    pill, tone, action, page = {
        status.PENDING: ("Not started", "mute", "Score", "start"),
        status.RUNNING: ("Running", "accent", "Continue", "scoring"),
        status.SCORED: ("Scored", "ok", "View", "review"),
        status.SIGNED: ("Signed", "ok", "View", "review"),
        status.NO_SHOW: ("No show", "warn", "View", "review"),
    }[run.status]
    # Staff moved it to Running: only Start's Advance counts what the rules give for showing up.
    if run.status == status.RUNNING and not (run.judge_log or {}).get("start", {}).get("advanced"):
        page = "start"
    if next_up:
        pill, tone = "Next up", "accent"
    return RunRow(
        run=run,
        pill=pill,
        tone=tone,
        action=action,
        url=judge_url(run, page),
        done=run.status in RescueRun.FINISHED_STATUSES,
        disputed=disputed,
    )


def matching(rows: list[RunRow], show: str) -> list[RunRow]:
    """``rows`` the filter ``show`` (a key of :data:`SHOWS`) keeps."""
    if show == "all":
        return rows
    return [r for r in rows if r.done == (show == "done")]
