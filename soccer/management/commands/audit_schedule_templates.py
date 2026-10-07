"""Report (and with --repair create) ScheduleTemplates missing after bulk/raw writes."""

from django.core.management.base import BaseCommand

from core.audit import actor_context
from core.models import Tournament
from soccer.models import ScheduleTemplate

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
        orphan_ids = list(
            Tournament.objects.filter(schedule_template__isnull=True)
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        if not orphan_ids:
            self.stdout.write(self.style.SUCCESS("No orphans — all tournaments have a template."))
        elif repair:
            # Per-row get_or_create, so auditlog logs each repair and a concurrent
            # signal-path insert is reused rather than raising; the post-run count is the
            # authoritative answer.
            with actor_context(None, event="schedule_template_repair"):
                for pk in orphan_ids:
                    ScheduleTemplate.objects.get_or_create(tournament_id=pk)
            repaired = ScheduleTemplate.objects.filter(tournament_id__in=orphan_ids).count()
            self.stdout.write(
                self.style.SUCCESS(
                    f"Attempted {len(orphan_ids)} insert(s); "
                    f"{repaired} tournament(s) now have a template."
                )
            )
        else:
            more = f" (showing first {_PREVIEW})" if len(orphan_ids) > _PREVIEW else ""
            self.stdout.write(
                f"Found {len(orphan_ids)} tournament(s) without a ScheduleTemplate{more}: "
                f"{orphan_ids[:_PREVIEW]}\n"
                "Re-run with --repair to create defaults-bearing templates for these tournaments."
            )
