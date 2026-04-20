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
            # Report-only path: we do need the full count, but printing
            # 10k ids would flood logs. Preview the first _PREVIEW and
            # announce the count.
            orphan_ids = list(orphan_qs)
            if not orphan_ids:
                self.stdout.write(
                    self.style.SUCCESS("No orphans — all tournaments have a template.")
                )
                return

            preview = orphan_ids[:_PREVIEW]
            more = f" (showing first {_PREVIEW})" if len(orphan_ids) > _PREVIEW else ""
            self.stdout.write(
                f"Found {len(orphan_ids)} tournament(s) without a ScheduleTemplate{more}: {preview}"
            )
            self.stdout.write(
                "Re-run with --repair to create defaults-bearing templates for these tournaments."
            )
            return

        # Repair path: stream PKs via iterator + chunked bulk_create so
        # the command is safe for arbitrarily large orphan sets. The
        # count we print is "rows attempted" — ignore_conflicts=True
        # means a concurrent signal-path insert between scan and write
        # silently no-ops, so the post-run count query below is the
        # authoritative "templates now present for those tournaments"
        # answer.
        attempted = 0
        seen_pks: list = []
        batch: list = []
        for pk in orphan_qs.iterator(chunk_size=_CHUNK):
            seen_pks.append(pk)
            batch.append(ScheduleTemplate(tournament_id=pk))
            if len(batch) >= _CHUNK:
                ScheduleTemplate.objects.bulk_create(batch, ignore_conflicts=True)
                attempted += len(batch)
                batch.clear()
        if batch:
            ScheduleTemplate.objects.bulk_create(batch, ignore_conflicts=True)
            attempted += len(batch)

        if attempted == 0:
            self.stdout.write(self.style.SUCCESS("No orphans — all tournaments have a template."))
            return

        # Verify post-hoc: how many of the orphans we saw now actually
        # have a template. A concurrent tournament delete between scan
        # and insert would leave seen_pks larger than the repaired set.
        repaired = ScheduleTemplate.objects.filter(tournament_id__in=seen_pks).count()
        self.stdout.write(
            self.style.SUCCESS(
                f"Attempted {attempted} insert(s); {repaired} tournament(s) now have a template."
            )
        )
