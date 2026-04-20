"""Detect and optionally repair Tournaments missing a ScheduleTemplate.

The ``post_save`` receiver on ``Tournament`` and the data migration
back-fill together cover the normal paths, but three gaps can still
leave a tournament without a template:

- Tournaments created between migration finish and signal-bearing code
  rollout.
- ``bulk_create`` / raw SQL / raw-signal (fixture) inserts that bypass
  the receiver.
- Any operator who deletes the template row directly.

Run this command post-deploy (and on a schedule in prod) to detect and
repair orphans. Default is report-only; pass ``--repair`` to create
defaults-bearing templates for any orphans found.
"""

from django.core.management.base import BaseCommand

from core.models import Tournament
from soccer.models import ScheduleTemplate


class Command(BaseCommand):
    help = "Report (and optionally repair) Tournaments missing a ScheduleTemplate."

    def add_arguments(self, parser):
        parser.add_argument(
            "--repair",
            action="store_true",
            help="Create a defaults-bearing ScheduleTemplate for each orphaned tournament.",
        )

    def handle(self, *args, repair: bool = False, **options):
        orphan_ids = list(
            Tournament.objects.filter(schedule_template__isnull=True)
            .values_list("pk", flat=True)
            .order_by("pk")
        )

        if not orphan_ids:
            self.stdout.write(self.style.SUCCESS("No orphans — all tournaments have a template."))
            return

        self.stdout.write(
            f"Found {len(orphan_ids)} tournament(s) without a ScheduleTemplate: {orphan_ids}"
        )

        if not repair:
            self.stdout.write(
                "Re-run with --repair to create defaults-bearing templates for these tournaments."
            )
            return

        # bulk_create(ignore_conflicts=True) is safe against concurrent
        # signal-path inserts that could race with this repair pass.
        created = ScheduleTemplate.objects.bulk_create(
            [ScheduleTemplate(tournament_id=pk) for pk in orphan_ids],
            ignore_conflicts=True,
        )
        self.stdout.write(self.style.SUCCESS(f"Repaired {len(created)} orphan(s)."))
