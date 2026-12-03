"""Shared write-side guards for Rescue runs.

Every write to a run (the run edit form and the three judge POSTs)
re-reads the run with ``select_for_update()`` inside
``transaction.atomic()`` and checks its status again under that lock, so a
sign-off that lands between page load and save is never overwritten. The
tournament row is locked first and its archive re-checked (#213).
"""

from django.shortcuts import get_object_or_404

from core.archive import lock_tournament
from rescue.models import RescueRun

#: Run statuses past which the judge UIs stop accepting scoring: SIGNED
#: means the team has signed off on the result, CANCELLED means the run never
#: happened. RUNNING/READY/PENDING/SCORED stay open, since re-judging (e.g. to
#: fix a mis-tap) is legitimate right up to sign-off. The judge views
#: soft-reject (``messages.error`` + redirect) rather than 403, like
#: ``rescue.views.maps._map_has_locked_runs``.
LOCKED_JUDGE_RUN_STATUSES = (
    RescueRun.Status.SIGNED,
    RescueRun.Status.CANCELLED,
    RescueRun.Status.NO_SHOW,
)

#: What a no-show run keeps in ``judge_log``: the marker ``clear_no_show`` looks for.
NO_SHOW_LOG = {"no_show": True}


def set_no_show(run, *, save=True):
    """Mark ``run`` a no-show: a played run with score 0 and no time, locked for the judge UIs
    like a signed one. The caller holds the row lock and has checked ``run.status`` is not in
    :data:`LOCKED_JUDGE_RUN_STATUSES`."""
    run.status = RescueRun.Status.NO_SHOW
    run.score = run.raw_score = run.time_seconds = 0
    run.judge_log = dict(NO_SHOW_LOG)
    if save:
        run.save(
            update_fields=[
                "status",
                "score",
                "raw_score",
                "time_seconds",
                "judge_log",
                "updated_at",
            ]
        )


def clear_no_show(run) -> None:
    """Drop the no-show marker of a run staff moved out of NO_SHOW (the 0 score stays)."""
    if run.judge_log == NO_SHOW_LOG:
        run.judge_log = {}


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
    return str(run.version)
