"""One notifier pass: plan due notifications, send what is queued, record the heartbeat.

Idempotent and safe to run concurrently, so a loop container, a host cron line or a task
queue worker can all call it. See ``core.notifications.passes``.

    python manage.py send_due_notifications            # one pass
    python manage.py send_due_notifications --dry-run  # show what would go out, write nothing
    python manage.py send_due_notifications --check    # exit 1 if the scheduler is unhealthy
"""

import argparse
import sys

from django.core.management.base import BaseCommand
from django.utils import timezone

from core.models import NotifierStatus
from core.notifications.models import TIMED_WORK_STALE
from core.notifications.passes import run_pass
from core.site_tasks import lapse_solved
from core.site_tasks.tournaments import clear_emptied_archives


class Command(BaseCommand):
    help = "Plan due notifications and send the queued ones (one pass; idempotent)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Preview notifications and queued mail without writes or sends.",
        )
        parser.add_argument(
            "--check",
            action="store_true",
            help=(
                "Exit 1 if the scheduler did not run this command within NOTIFIER_STALE_SECONDS "
                "or generate_regular_notifications within "
                f"{int(TIMED_WORK_STALE.total_seconds() // 60)} minutes, the last pass failed, or "
                "PUBLIC_BASE_URL is missing in production."
            ),
        )
        # "Run now" on the Sending messages page: not the scheduler's own pass.
        parser.add_argument("--manual", action="store_true", help=argparse.SUPPRESS)

    def handle(self, *args, **options):
        if options["check"]:
            status = NotifierStatus.current() or NotifierStatus()
            if problem := status.health_problem():
                self.stderr.write(problem)
                sys.exit(1)
            self.stdout.write("OK")
            return
        # Read before the pass stamps it: when the scheduler last ran.
        status = NotifierStatus.current()
        last_pass = status and status.scheduler_pass_at
        result = run_pass(dry_run=options["dry_run"], manual=options["manual"])
        if not options["dry_run"]:
            now = timezone.now()
            # Once a day, by the scheduler's first pass of the day (UTC).
            if not options["manual"] and (last_pass is None or last_pass.date() < now.date()):
                clear_emptied_archives()
            # The site admins' acknowledged problems that are solved come back if they recur.
            lapse_solved(now)
        drained = result.drain
        if options["dry_run"]:
            self.stdout.write(
                f"Would send {len(drained.would_send) + drained.would_send_new} notification(s)."
            )
            if result.scheduled_mailings_omitted:
                self.stderr.write(
                    f"{result.scheduled_mailings_omitted} due scheduled mailing(s) not forecast. "
                    "Dry-run does not expand scheduled mailings."
                )
        else:
            self.stdout.write(
                f"sent={drained.sent} retried={drained.retried} failed={drained.failed} "
                f"dropped={drained.dropped}"
            )
        if drained.retried or drained.failed:  # Run now on the Sending messages page warns
            self.stderr.write(
                f"{drained.retried + drained.failed} message(s) could not be sent; "
                "Outgoing messages shows why."
            )
        if drained.unexpanded:
            mailings = ", ".join(map(str, drained.unexpanded))
            self.stderr.write(f"Mailing(s) {mailings} could not be expanded; see the server log.")
        if drained.blocked:
            self.stderr.write(f"Stopped early: {drained.blocked}")
        if result.planner_error:
            self.stderr.write(result.planner_error)
