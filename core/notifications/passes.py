"""One notifier pass: plan what is due, then drain the outbox, then record a heartbeat.

``run_pass`` is what ``manage.py send_due_notifications`` calls. It holds no state of its
own, so any scheduler (a loop container, cron, a task queue worker) can call it, and two
callers at once are safe: messages are unique by ``dedupe_key``, and the outbox claims rows
with ``skip_locked``.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from core.models import Mailing, NotifierStatus, OutboundEmail, Tournament
from core.notifications.outbox import DrainResult, drain

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Planner:
    due: Callable
    write: Callable


#: Planners run first on each pass, by name.
PLANNERS: dict[str, Planner] = {}


def register_planner(name: str, due: Callable, *, write: Callable | None = None) -> None:
    """Plan every unarchived tournament on every pass. ``due(tournament, now)`` returns the
    unsaved messages to queue and writes nothing: the dry run forecasts with it. A planner that
    writes more than messages gives ``write(tournament, now)``, which queues them itself.
    ``name`` starts the problem text: "<name> failed for: <slugs>"."""
    PLANNERS[name] = Planner(
        due, write or (lambda tournament, now: queue_new(due(tournament, now)))
    )


def _new(messages: list[OutboundEmail]) -> list[OutboundEmail]:
    """The messages whose ``dedupe_key`` is not stored yet."""
    if not messages:
        return []
    taken = set(
        OutboundEmail.objects.filter(dedupe_key__in=[m.dedupe_key for m in messages]).values_list(
            "dedupe_key", flat=True
        )
    )
    return [m for m in messages if m.dedupe_key not in taken]


def queue_new(messages: list[OutboundEmail]) -> list[OutboundEmail]:
    """Store the messages not queued before, also when another pass races; returns those stored."""
    new = _new(messages)
    if not new:
        return []
    try:
        with transaction.atomic():
            return OutboundEmail.objects.bulk_create(new)
    except IntegrityError:  # the other pass queued some of them: one at a time then
        stored = []
        for message in new:
            try:
                with transaction.atomic():
                    message.save()
                stored.append(message)
            except IntegrityError:
                continue
        return stored


def plan_due(now, *, dry_run: bool = False) -> tuple[list[OutboundEmail], str]:
    """Run every planner. Returns what a dry run would queue, and the problem text: a tournament
    that breaks a planner does not stop the other tournaments or planners."""
    from core.notifications import planner  # noqa: F401 (registers core's planners)

    tournaments = list(
        Tournament.objects.filter(is_archived=False).select_related("notification_settings")
    )
    forecast, problems = [], []
    for name, entry in PLANNERS.items():
        failed = []
        for tournament in tournaments:
            try:
                if dry_run:
                    forecast += entry.due(tournament, now)
                else:
                    entry.write(tournament, now)
            except Exception:
                logger.exception("Notifier: %s failed for %s", name, tournament.slug)
                failed.append(tournament.slug)
        if failed:
            problems.append(f"{name} failed for: {', '.join(failed)}")
    return _new(forecast), "; ".join(problems)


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
    now = now or timezone.now()
    if dry_run:
        planned, problem = plan_due(now, dry_run=True)
        omitted = Mailing.objects.filter(
            status=Mailing.Status.SCHEDULED,
            send_at__lte=now,
            tournament__is_archived=False,
        ).count()
        return PassResult(drain(now, dry_run=True, planned=planned), problem, omitted)
    started = time.monotonic()
    _, planner_error = plan_due(now)
    # A Run now happens inside a web request; the scheduler sends the rest.
    result = drain(now, limit=manual_batch() if manual else None)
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
