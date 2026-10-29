"""Sync the due iCal calendar feeds (#411).

    python manage.py sync_calendar_feeds --once          # one pass, for cron: */5 * * * *
    python manage.py sync_calendar_feeds                 # loop every --every seconds (a container)
    python manage.py sync_calendar_feeds --feed 7        # one feed now, whatever its interval
    python manage.py sync_calendar_feeds --dry-run       # list what would run, write nothing

A feed is due when its interval has passed since the last attempt, its tournament is not
archived and today is within 14 days before the start to a day after the end. A pass is
idempotent and safe to run beside "Sync now". The loop stops cleanly on SIGTERM / SIGINT.
"""

import signal
import time

from django.core.management.base import BaseCommand

from core.ical.runner import run_due


class Command(BaseCommand):
    help = "Sync the iCal calendar feeds that are due."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="One pass, then exit.")
        parser.add_argument(
            "--feed", type=int, help="Sync this feed id now (ignores the interval)."
        )
        parser.add_argument(
            "--dry-run", action="store_true", help="List the due feeds; write nothing."
        )
        parser.add_argument(
            "--every", type=int, default=60, help="Seconds between passes when looping."
        )

    def handle(self, *args, **options):
        stop = {"now": False}

        def request_stop(signum, frame):
            stop["now"] = True

        looping = not (options["once"] or options["dry_run"] or options["feed"])
        if looping:
            signal.signal(signal.SIGTERM, request_stop)
            signal.signal(signal.SIGINT, request_stop)
        while True:
            result = run_due(
                feed_id=options["feed"],
                dry_run=options["dry_run"],
                trigger="command" if options["feed"] else "scheduled",
            )
            self._report(result, options["dry_run"])
            if not looping or stop["now"]:
                return
            for _ in range(max(options["every"], 1)):
                if stop["now"]:
                    return
                time.sleep(1)

    def _report(self, result, dry_run):
        if dry_run:
            self.stdout.write(f"Would sync {len(result.due)} feed(s): {sorted(result.due)}")
            return
        for run in result.runs:
            self.stdout.write(
                f"feed={run.feed_id} status={run.status} added={run.added} updated={run.updated} "
                f"removed={run.removed} flagged={run.flagged}"
                + (f" error={run.error}" if run.error else "")
            )
        if result.skipped_budget:
            self.stderr.write(
                f"Pass budget used up; {result.skipped_budget} feed(s) wait for the next pass."
            )
        if not result.runs and not result.skipped_budget:
            self.stdout.write("Nothing due.")
