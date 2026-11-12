"""One notifier pass: plan what is due, then drain the outbox, then record a heartbeat.

``run_pass`` is what ``manage.py send_due_notifications`` calls. It holds no state of its
own, so any scheduler (a loop container, cron, a task queue worker) can call it, and two
callers at once are safe: planners lock per tournament and refuse duplicates by
``dedupe_key``, and the outbox claims rows with ``skip_locked``.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from django.utils import timezone

from core.models import Mailing, NotifierStatus
from core.notifications.outbox import DrainResult, drain

logger = logging.getLogger(__name__)

#: Planners run first on each pass: ``fn(now)`` inserts due deliveries. Later PRs register
#: the reminder and change planner here.
PLANNERS: list[Callable] = []


def register_planner(fn: Callable) -> Callable:
    if fn not in PLANNERS:
        PLANNERS.append(fn)
    return fn


@dataclass
class PassResult:
    drain: DrainResult
    error: str = ""
    scheduled_mailings_omitted: int = 0


def run_pass(now=None, *, dry_run: bool = False) -> PassResult:
    from core.notifications import planner  # registers plan_all

    now = now or timezone.now()
    if dry_run:
        planned, error = planner.preview_all(now)
        omitted = Mailing.objects.filter(
            status=Mailing.Status.SCHEDULED,
            send_at__lte=now,
            tournament__is_archived=False,
        ).count()
        return PassResult(drain(now, dry_run=True, planned=planned), error, omitted)
    started = time.monotonic()
    error = ""
    if not dry_run:
        for planner in PLANNERS:
            try:
                planner(now)
            except Exception as exc:
                logger.exception(
                    "Notification planner %s failed", getattr(planner, "__name__", planner)
                )
                error = f"{getattr(planner, '__name__', 'planner')}: {exc}"
    result = drain(now, dry_run=dry_run)
    if not dry_run:
        status = NotifierStatus.get()
        status.last_pass_at = timezone.now()
        status.last_pass_ms = int((time.monotonic() - started) * 1000)
        status.sent_last_pass = result.sent
        error = error or (f"Stopped: {result.blocked}" if result.blocked else "")
        if error:
            status.last_error = error
            status.last_error_at = status.last_pass_at
        status.save()
    return PassResult(drain=result, error=error)
