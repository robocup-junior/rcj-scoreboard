"""Report (and with --repair create) ScheduleTemplates for tournaments missing one.

The post_save receiver covers normal creation; bulk_create, raw SQL and manual
deletes can still leave orphans. Report-only by default.
"""

from django.core.management.base import BaseCommand

from core.models import Tournament
from soccer.models import ScheduleTemplate

_CHUNK = 500
_PREVIEW = 20


class Command(BaseCommand):
    help = "Report (and optionally repair) Tournaments missing a ScheduleTemplate."

    def add_arguments(self, parser):
        parser.add_argument(
            "--repair",
            action="store_true",
            help="Create a defaults-bearing ScheduleTemplate for each orphaned tournament.",
        )

    def handle(self, *args, repair: bool = False, **options):
        orphan_qs = (
            Tournament.objects.filter(schedule_template__isnull=True)
            .values_list("pk", flat=True)
            .order_by("pk")
        )
        if not repair:
            return self._report(list(orphan_qs))

        # ignore_conflicts: a concurrent signal-path insert between scan and
        # write must not raise, so the post-run count is the authoritative answer.
        attempted, seen_pks, batch = 0, [], []
        for pk in orphan_qs.iterator(chunk_size=_CHUNK):
            seen_pks.append(pk)
            batch.append(ScheduleTemplate(tournament_id=pk))
            if len(batch) >= _CHUNK:
                attempted += self._flush(batch)
        attempted += self._flush(batch)
        if attempted == 0:
            self.stdout.write(self.style.SUCCESS("No orphans — all tournaments have a template."))
            return
        repaired = ScheduleTemplate.objects.filter(tournament_id__in=seen_pks).count()
        self.stdout.write(
            self.style.SUCCESS(
                f"Attempted {attempted} insert(s); {repaired} tournament(s) now have a template."
            )
        )

    @staticmethod
    def _flush(batch):
        n = len(batch)
        if batch:
            ScheduleTemplate.objects.bulk_create(batch, ignore_conflicts=True)
            batch.clear()
        return n

    def _report(self, orphan_ids):
        if not orphan_ids:
            self.stdout.write(self.style.SUCCESS("No orphans — all tournaments have a template."))
            return
        more = f" (showing first {_PREVIEW})" if len(orphan_ids) > _PREVIEW else ""
        self.stdout.write(
            f"Found {len(orphan_ids)} tournament(s) without a ScheduleTemplate{more}: "
            f"{orphan_ids[:_PREVIEW]}"
        )
        self.stdout.write(
            "Re-run with --repair to create defaults-bearing templates for these tournaments."
        )
