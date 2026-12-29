"""Shared write-side guards for Rescue runs.

Every write to a run (the run edit form and the three judge POSTs)
re-reads the run with ``select_for_update()`` inside
``transaction.atomic()`` and checks its status again under that lock, so a
sign-off that lands between page load and save is never overwritten. The
tournament row is locked first and its archive re-checked (#213).
"""

from django.shortcuts import get_object_or_404
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from core.archive import lock_tournament
from core.concurrency import token_for
from rescue.models import RescueRun

#: Run statuses past which the judge UIs stop accepting scoring: SIGNED
#: means the team has signed off on the result, NO_SHOW that the team did not come.
#: RUNNING/PENDING/SCORED stay open, since re-judging (e.g. to
#: fix a mis-tap) is legitimate right up to sign-off. The judge views
#: soft-reject (``messages.error`` + redirect) rather than 403, like
#: ``rescue.views.maps._map_has_locked_runs``.
LOCKED_JUDGE_RUN_STATUSES = (
    RescueRun.Status.SIGNED,
    RescueRun.Status.NO_SHOW,
)

#: What a no-show run keeps in ``judge_log``: the marker ``clear_no_show`` looks for.
NO_SHOW_LOG = {"no_show": True}


#: What a status move or a judge's no-show writes.
_RESULT_FIELDS = [
    "status",
    "score",
    "raw_score",
    "time_seconds",
    "judge_log",
    "rule_version",
    "updated_at",
]


def set_no_show(run, *, save=True):
    """Mark ``run`` a no-show: a played run with score 0 and no time, locked for the judge UIs
    like a signed one. The caller holds the row lock and has checked ``run.status`` is not in
    :data:`LOCKED_JUDGE_RUN_STATUSES`."""
    run.status = RescueRun.Status.NO_SHOW
    run.score = run.raw_score = run.time_seconds = 0
    run.judge_log = dict(NO_SHOW_LOG)
    run.rule_version = None
    if save:
        run.save(update_fields=_RESULT_FIELDS)


def clear_no_show(run) -> None:
    """Drop the no-show marker of a run staff moved out of NO_SHOW (the 0 score stays)."""
    if run.judge_log == NO_SHOW_LOG:
        run.judge_log = {}


def has_result(run) -> bool:
    """Whether the run carries a result: a score, a time or a judge log of a judged run (the
    no-show marker is not one)."""
    log = run.judge_log if run.judge_log != NO_SHOW_LOG else None
    return bool(run.score or run.raw_score or run.time_seconds or log)


def reset_result(run) -> None:
    """Clear what judging wrote: score, raw score, time, the judge log and the rule version. The
    run's place on the schedule (time, field, map, judges), its team and round, the adjustment and
    the comment stay (staff set them, not the judge)."""
    run.score = run.raw_score = run.time_seconds = 0
    run.judge_log = {}
    run.rule_version = None


#: Moving a run to Not started wipes its result.
CLEARING_STATUSES = (RescueRun.Status.PENDING,)

#: What the Runs page's bulk "Set status" offers (Running and Signed come from the judge screen).
BULK_STATUS_CHOICES = [
    (RescueRun.Status.PENDING, pgettext_lazy("run", "Not started")),
    (RescueRun.Status.NO_SHOW, pgettext_lazy("run", "No show")),
    (RescueRun.Status.SCORED, _("Scored (reopens a signed run)")),
]

#: Why a run is left as it is: it has the status already, or no result for it.
_ALREADY = {
    RescueRun.Status.PENDING: _("already not started"),
    RescueRun.Status.RUNNING: _("already running"),
    RescueRun.Status.SCORED: _("already scored"),
    RescueRun.Status.SIGNED: _("already signed"),
    RescueRun.Status.NO_SHOW: _("already no show"),
}
_NO_RESULT = {
    RescueRun.Status.SCORED: _("no result to mark as scored"),
    RescueRun.Status.SIGNED: _("no result to mark as signed"),
}


def plan_status(run, to) -> tuple[str | None, bool]:
    """Whether ``run`` may move to ``to`` (the one rule table of the run's edit form and the Runs
    page's bulk "Set status"): ``(refusal, destroys)``. ``refusal`` is the reason it is left as it
    is (``None``: it moves); ``destroys`` is whether the move wipes a judged result (the bulk bar
    asks first).

    From -> to (``status_change`` applies it; a run already there is skipped):

    - Signed (locked by the team's sign-off) moves only to Scored, which keeps the result.
    - Not started: from Running, Scored or No show the result is wiped (``reset_result``) and a
      no-show marker dropped.
    - Running: from Not started or No show only the status changes (a no-show marker is dropped);
      from Scored it reopens the run and keeps the result.
    - Scored: needs a result (a score, a time or a judge log); keeps it. Signed likewise, from
      Running or Scored only.
    - No show: only from Not started, as the judge's button: score 0, no time, locked.
    """
    S = RescueRun.Status
    frm = run.status
    if frm == to:
        return str(_ALREADY[to]), False
    if frm == S.SIGNED and to != S.SCORED:
        return str(_("signed off (locked); reopen it as Scored first")), False
    result = has_result(run)
    if to == S.NO_SHOW:
        if frm not in RescueRun.UNPLAYED_STATUSES:
            return str(_("only runs not yet started become a no show")), False
    elif to in (S.SCORED, S.SIGNED):
        if not result:
            return str(_NO_RESULT[to]), False
        if to == S.SIGNED and frm not in (S.RUNNING, S.SCORED):
            return str(_("only a Running or Scored run is signed")), False
    return None, to in CLEARING_STATUSES and result


def plan_bulk_status(run, to) -> tuple[str | None, bool]:
    """:func:`plan_status` for the Runs page's bulk bar, which offers only Not started, No show
    and Scored, and Scored only to reopen a Signed run."""
    S = RescueRun.Status
    if to not in dict(BULK_STATUS_CHOICES):
        return str(_("that status is set on the judge screen")), False
    if to == S.SCORED and run.status != S.SIGNED:
        return str(_("only a signed run is reopened as Scored")), False
    return plan_status(run, to)


def status_change(run, to, *, save=True) -> None:
    """Move ``run`` to ``to`` as :func:`plan_status` allows (the caller checked it, holds the row
    lock) and leave the data consistent: a wiped result, or the no-show score 0, or the marker
    dropped."""
    S = RescueRun.Status
    if to == S.NO_SHOW:
        set_no_show(run, save=False)
    elif to in CLEARING_STATUSES:
        reset_result(run)
    else:
        clear_no_show(run)
    run.status = to
    if save:
        run.save(update_fields=_RESULT_FIELDS)


class InvalidJudgeLog(ValueError):
    """The browser-submitted judge log does not match the run's map."""


class JudgeRunLocked(Exception):
    """The run's status, read under the row lock, is in
    :data:`LOCKED_JUDGE_RUN_STATUSES`."""

    def __init__(self, run):
        super().__init__(run.status)
        self.run = run


def lock_run(stage, run_pk):
    """The run of ``stage``, re-read with a row lock held until the caller's
    transaction ends. Must be called inside ``transaction.atomic()``; any
    status or score read before this call may already be stale.

    Takes the tournament lock first and raises
    ``core.archive.TournamentArchived`` when the locked tournament is archived:
    the view's dispatch check ran before the lock."""
    lock_tournament(stage.league.tournament_id)
    return get_object_or_404(RescueRun.objects.select_for_update(), pk=run_pk, stage=stage)


def lock_run_for_judging(stage, run_pk):
    """:func:`lock_run`, raising :class:`JudgeRunLocked` when the locked
    run may no longer be judged."""
    run = lock_run(stage, run_pk)
    if run.status in LOCKED_JUDGE_RUN_STATUSES:
        raise JudgeRunLocked(run)
    return run


def run_version(run) -> str:
    """The run's one stale token (``RescueRun.version``, bumped by every save) as the edit form
    carries it; the calendar sends the same number."""
    return str(token_for(run))
