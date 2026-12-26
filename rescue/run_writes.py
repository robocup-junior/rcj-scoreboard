"""Shared write-side guards for Rescue runs.

Every write to a run (the run edit form and the judge pages' POSTs)
re-reads the run with ``select_for_update()`` inside
``transaction.atomic()`` and checks its status again under that lock, so a
sign-off that lands between page load and save is never overwritten. The
tournament row is locked first and its archive re-checked (#213).
"""

from django.shortcuts import get_object_or_404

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


def _withdraw_signatures(run, reason: str) -> None:
    """Withdraw the run's signatures (kept, not live): a result that is wiped or replaced is no longer
    what was signed."""
    from rescue.judge.models import RunSignature

    RunSignature.withdraw(run, reason)


def generation(log) -> int:
    """How often the run's judge entries were wiped: a tablet's copy from before the last wipe is
    not the run's any more."""
    return log.get("generation", 0) if isinstance(log, dict) else 0


def bare_log(log):
    """The judge log without the wipe counter: what says whether anything was judged."""
    if not isinstance(log, dict):
        return log
    return {k: v for k, v in log.items() if k != "generation"}


def change_team(run) -> None:
    """``run`` (not submitted) is given another team: the signatures and the start checks were for
    the old one, and a judge page opened before must not write or submit for the new one. The
    entries stay."""
    log = {**(run.judge_log or {}), "generation": generation(run.judge_log) + 1}
    if "start" in log:
        log["start"] = {k: v for k, v in log["start"].items() if k not in ("checks", "reasons")}
    run.judge_log = log
    _withdraw_signatures(run, "The team of the run was changed")


def _wipe(run, marker: dict) -> None:
    """Replace the judge log with ``marker``; wiping judged entries counts one more generation."""
    count = generation(run.judge_log) + (bare_log(run.judge_log) not in ({}, NO_SHOW_LOG))
    run.judge_log = {**marker, "generation": count} if count else dict(marker)


def set_no_show(run, *, save=True):
    """Mark ``run`` a no-show: a played run with score 0 that took the whole run time (the rules'
    limit; 0 when they set none), locked for the judge UIs like a signed one. The caller holds the
    row lock and has checked the run may become one (the judge's button: not locked, not
    submitted; the staff paths: :func:`plan_status`)."""
    from rescue.rules.service import time_limit

    run.status = RescueRun.Status.NO_SHOW
    run.score = run.raw_score = 0
    run.time_seconds = time_limit(run.stage_id) or 0
    _wipe(run, NO_SHOW_LOG)
    run.rule_version = None
    _withdraw_signatures(run, "The run was set to No show")
    if save:
        run.save(update_fields=_RESULT_FIELDS)


def clear_no_show(run) -> None:
    """Drop the no-show marker of a run staff moved out of NO_SHOW (the 0 score stays)."""
    if bare_log(run.judge_log) == NO_SHOW_LOG:
        count = generation(run.judge_log)
        run.judge_log = {"generation": count} if count else {}


def has_result(run) -> bool:
    """Whether the run carries a result: a score, a time or a judge log of a judged run (a
    no-show's marker and its time, the run limit, are not one)."""
    log = bare_log(run.judge_log)
    if log == NO_SHOW_LOG:
        return bool(run.score or run.raw_score)
    return bool(run.score or run.raw_score or run.time_seconds or log)


def reset_result(run) -> None:
    """Clear what judging wrote: score, raw score, time, the judge log and the rule version. The
    run's place on the schedule (time, field, map, judges), its team and round, the adjustment and
    the comment stay (staff set them, not the judge)."""
    run.score = run.raw_score = run.time_seconds = 0
    _wipe(run, {})
    run.rule_version = None
    _withdraw_signatures(run, "The result was cleared (the run was set to Not started)")


#: Moving a run to Not started wipes its result.
CLEARING_STATUSES = (RescueRun.Status.PENDING,)

#: What the Runs page's bulk "Set status" offers (Running and Signed come from the judge screen).
BULK_STATUS_CHOICES = [
    (RescueRun.Status.PENDING, "Not started"),
    (RescueRun.Status.NO_SHOW, "No show"),
    (RescueRun.Status.SCORED, "Scored (for a signed run)"),
]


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
      from Scored it keeps the result. A run the judge submitted stays locked for the judge, so
      it never moves to Running here: that is Reopen (D115, with its reason).
    - Scored: needs a result (a score, a time or a judge log); keeps it. Signed likewise, from
      Running or Scored only.
    - No show: only from Not started on the staff paths (the judge's button also takes a Running
      run): score 0, the run limit as time, locked.
    """
    S = RescueRun.Status
    frm = run.status
    if frm == to:
        return f"already {S(to).label.lower()}", False
    if to == S.RUNNING and is_submitted(run):
        return "submitted by the judge; use Reopen on the run page", False
    if frm == S.SIGNED and to != S.SCORED:
        return "signed off (locked); set it to Scored first", False
    result = has_result(run)
    if to == S.NO_SHOW:
        if frm not in RescueRun.UNPLAYED_STATUSES:
            return "only runs not yet started become a no show", False
    elif to in (S.SCORED, S.SIGNED):
        if not result:
            return f"no result to mark as {S(to).label.lower()}", False
        if to == S.SIGNED and frm not in (S.RUNNING, S.SCORED):
            return "only a Running or Scored run is signed", False
    return None, to in CLEARING_STATUSES and result


def plan_bulk_status(run, to) -> tuple[str | None, bool]:
    """:func:`plan_status` for the Runs page's bulk bar, which offers only Not started, No show
    and Scored, and Scored only to reopen a Signed run."""
    S = RescueRun.Status
    if to not in dict(BULK_STATUS_CHOICES):
        return "that status is set on the judge screen", False
    if to == S.SCORED and run.status != S.SIGNED:
        return "only a signed run is moved to Scored here", False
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


def is_submitted(run) -> bool:
    """The judge pressed Submit on the new judge pages (the server wrote ``submitted``); only a
    reopen takes it away."""
    log = run.judge_log
    return isinstance(log, dict) and "submitted" in log


def judge_locked(run) -> bool:
    """Whether the new judge pages accept no more entries: signed, no show or submitted (a Scored
    run is still open to the old pages and to staff, so only its ``submitted`` mark locks it)."""
    return run.status in LOCKED_JUDGE_RUN_STATUSES or is_submitted(run)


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


def lock_run_for_judging(stage, run_pk, *, submitted_locks=False):
    """:func:`lock_run`, raising :class:`JudgeRunLocked` when the locked run may no longer be
    judged (``submitted_locks``: the new judge pages, where Submit locks a Scored run too)."""
    run = lock_run(stage, run_pk)
    if judge_locked(run) if submitted_locks else run.status in LOCKED_JUDGE_RUN_STATUSES:
        raise JudgeRunLocked(run)
    return run


def run_version(run) -> str:
    """The run's one stale token (``RescueRun.version``, bumped by every save) as the edit form
    carries it; the calendar sends the same number."""
    return str(token_for(run))
