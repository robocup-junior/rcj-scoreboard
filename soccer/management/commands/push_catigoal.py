"""Push locally-entered results back to CatiGoal for a tournament (issue #100).

Usage:
  manage.py push_catigoal <local-slug>              # dry run (default): shows
                                                    # what would be pushed
  manage.py push_catigoal <local-slug> --commit     # actually write to CatiGoal

Credentials come from settings (CATIGOAL_USERNAME / CATIGOAL_PASSWORD /
CATIGOAL_BASE_URL), overridable with flags. Dry run needs no credentials and
performs no network writes.
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core.models import Tournament
from soccer.catigoal.client import CatigoalError
from soccer.catigoal.push import push_results
from soccer.catigoal.write_client import CatigoalSession


class Command(BaseCommand):
    help = "Push a tournament's completed results back to CatiGoal."

    def add_arguments(self, parser):
        parser.add_argument("slug", help="Local tournament slug.")
        parser.add_argument(
            "--commit",
            action="store_true",
            help="Actually push to CatiGoal. Without this, runs a dry run.",
        )
        parser.add_argument("--base-url", default=None)
        parser.add_argument("--username", default=None)
        parser.add_argument("--password", default=None)

    def handle(self, *args, **opts):
        try:
            tournament = Tournament.objects.get(slug=opts["slug"])
        except Tournament.DoesNotExist:
            raise CommandError(f"No tournament with slug {opts['slug']!r}.") from None

        commit = opts["commit"]
        session = None
        if commit:
            base_url = opts["base_url"] or settings.CATIGOAL_BASE_URL
            username = opts["username"] or settings.CATIGOAL_USERNAME
            password = opts["password"] or settings.CATIGOAL_PASSWORD
            try:
                session = CatigoalSession(base_url=base_url).login(username, password)
            except CatigoalError as exc:
                raise CommandError(f"CatiGoal login failed: {exc}") from exc

        try:
            report = push_results(tournament, session, dry_run=not commit)
        except CatigoalError as exc:
            raise CommandError(str(exc)) from exc

        s = report.summary()
        mode = "COMMIT" if commit else "DRY RUN"
        self.stdout.write(f"[{mode}] {tournament.slug}: {s}")
        for item in report.pushed:
            verb = "would push" if report.dry_run else "pushed"
            self.stdout.write(f"  {verb}: match {item.number} ({item.code}) -> {item.payload}")
        for item in report.failed:
            self.stdout.write(
                self.style.ERROR(f"  FAILED match {item.number} ({item.code}): {item.error}")
            )
        if report.dry_run:
            self.stdout.write(
                self.style.WARNING("DRY RUN — nothing written. Re-run with --commit.")
            )
        else:
            self.stdout.write(self.style.SUCCESS(f"Pushed {s['pushed']} result(s) to CatiGoal."))
