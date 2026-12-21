"""One notifier pass: plan due notifications, send what is queued, record the heartbeat.

Idempotent and safe to run concurrently, so a loop container, a host cron line or a task
queue worker can all call it. See ``core.notifications.passes``.

    python manage.py send_due_notifications            # one pass
    python manage.py send_due_notifications --dry-run  # show what would go out, write nothing
    python manage.py send_due_notifications --check    # exit 1 if no pass ran recently or the last one failed
"""

import sys

from django.core.management.base import BaseCommand

from core.models import NotifierStatus
from core.notifications.passes import run_pass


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
            help="Exit 1 if the last pass is older than NOTIFIER_STALE_SECONDS.",
        )

    def handle(self, *args, **options):
        if options["check"]:
            status = NotifierStatus.objects.filter(pk=1).first()
            if status is None or status.is_stale():
                self.stderr.write("No recent notifier pass.")
                sys.exit(1)
            if status.planning_failed():
                self.stderr.write(f"The last pass failed: {status.last_error}")
                sys.exit(1)
            self.stdout.write("OK")
            return
        result = run_pass(dry_run=options["dry_run"])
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
        if result.error:
            self.stderr.write(result.error)
