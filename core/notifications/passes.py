"""One notifier pass: plan what is due, send waiting mail and push, then record a heartbeat.

``run_pass`` is what ``manage.py send_due_notifications`` calls. It holds no state of its
own, so any scheduler (a loop container, cron, a task queue worker) can call it, and two
callers at once are safe: planners lock per tournament and refuse duplicates by
``dedupe_key``, and the outbox claims rows with ``skip_locked``.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from django.conf import settings
from django.utils import timezone

from core.models import Mailing, NotifierStatus
from core.notifications.outbox import DrainResult, drain
from core.notifications.push.drain import drain_push

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Planner:
    #: ``plan(now)`` inserts the due deliveries.
    plan: Callable
    #: ``preview(now)`` returns ``(unsaved deliveries, error text)``: what ``plan`` would insert
    #: now, writing nothing. ``--dry-run`` forecasts with it.
    preview: Callable


#: Planners run first on each pass.
PLANNERS: list[Planner] = []


def register_planner(plan: Callable, *, preview: Callable) -> Callable:
    """Run ``plan`` on every pass. ``preview`` is required so the dry run cannot miss a planner:
    one that queues no mail passes a preview that returns ``([], "")``."""
    if all(p.plan is not plan for p in PLANNERS):
        PLANNERS.append(Planner(plan, preview))
    return plan


def _name(fn) -> str:
    return getattr(fn, "__name__", "planner")


@dataclass
class PassResult:
    drain: DrainResult
    #: What the planners reported (empty if none failed); a stop of the drain is ``drain.blocked``.
    planner_error: str = ""
    scheduled_mailings_omitted: int = 0

    @property
    def error(self) -> str:
        """The heartbeat's problem text: the planner error, else the stop as "Stopped: ..."."""
        stop = f"Stopped: {self.drain.blocked}" if self.drain.blocked else ""
        return self.planner_error or stop


def manual_batch() -> int:
    """How many messages a Run now claims: what fits the web worker's time limit."""
    return max(1, settings.MAIL_BATCH_SECONDS // settings.EMAIL_TIMEOUT)


def run_pass(now=None, *, dry_run: bool = False, manual: bool = False) -> PassResult:
    from core.notifications import planner  # noqa: F401 (registers plan_all)

    now = now or timezone.now()
    if dry_run:
        planned, errors = [], []
        for p in PLANNERS:
            try:
                rows, error = p.preview(now)
            except Exception as exc:
                logger.exception("Previewing notification planner %s failed", _name(p.plan))
                errors.append(f"{_name(p.plan)}: {exc}")
                continue
            planned.extend(rows)
            if error:
                errors.append(error)
        omitted = Mailing.objects.filter(
            status=Mailing.Status.SCHEDULED,
            send_at__lte=now,
            tournament__is_archived=False,
        ).count()
        return PassResult(drain(now, dry_run=True, planned=planned), "; ".join(errors), omitted)
    started = time.monotonic()
    planner_error = ""
    for p in PLANNERS:
        try:
            p.plan(now)
        except Exception as exc:
            logger.exception("Notification planner %s failed", _name(p.plan))
            planner_error = f"{_name(p.plan)}: {exc}"
    # A Run now happens inside a web request; the scheduler sends the rest.
    result = drain(now, limit=manual_batch() if manual else None)
    try:  # after the mail, whose numbers and heartbeat stay about mail
        drain_push(manual=manual)
    except Exception:
        logger.exception("Sending push notifications failed")
    status = NotifierStatus.get()
    status.last_pass_at = timezone.now()
    status.last_pass_manual = manual
    status.last_pass_ms = int((time.monotonic() - started) * 1000)
    status.sent_last_pass = result.sent
    fields = ["last_pass_at", "last_pass_manual", "last_pass_ms", "sent_last_pass"]
    if not manual:
        status.scheduler_pass_at = status.last_pass_at
        fields.append("scheduler_pass_at")
    pass_result = PassResult(drain=result, planner_error=planner_error)
    error = pass_result.error
    if error:
        status.last_error = error
        status.last_error_at = status.last_pass_at
        fields += ["last_error", "last_error_at"]
    # Only these fields: the timed-work loop stamps ``timed_work_at`` on the same row meanwhile.
    status.save(update_fields=fields)
    return pass_result
