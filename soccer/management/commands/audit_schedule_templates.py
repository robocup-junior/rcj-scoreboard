"""Report (and with --repair create) ScheduleTemplates for tournaments missing one.

The post_save receiver covers normal creation; bulk_create, raw SQL and manual deletes
can still leave orphans.
"""

from django.core.management.base import BaseCommand

from core.models import Tournament
from soccer.models import ScheduleTemplate

_CHUNK = 500
_PREVIEW = 20
_CLEAN = "No orphans — all tournaments have a template."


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
            self.stdout.write(self.style.SUCCESS(_CLEAN))
        elif repair:
            self._repair(orphan_ids)
        else:
            more = f" (showing first {_PREVIEW})" if len(orphan_ids) > _PREVIEW else ""
            self.stdout.write(
                f"Found {len(orphan_ids)} tournament(s) without a ScheduleTemplate{more}: "
                f"{orphan_ids[:_PREVIEW]}"
            )
            self.stdout.write(
                "Re-run with --repair to create defaults-bearing templates for these tournaments."
            )

    def _repair(self, orphan_ids):
        # ignore_conflicts: a concurrent signal-path insert between scan and write must not
        # raise, so the post-run count is the authoritative answer.
        ScheduleTemplate.objects.bulk_create(
            [ScheduleTemplate(tournament_id=pk) for pk in orphan_ids],
            batch_size=_CHUNK,
            ignore_conflicts=True,
        )
        repaired = ScheduleTemplate.objects.filter(tournament_id__in=orphan_ids).count()
        self.stdout.write(
            self.style.SUCCESS(
                f"Attempted {len(orphan_ids)} insert(s); "
                f"{repaired} tournament(s) now have a template."
            )
        )
