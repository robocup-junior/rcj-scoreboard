"""Report (and with --repair create) ScheduleTemplates missing after bulk/raw writes."""

from auditlog.models import LogEntry
from django.core.management.base import BaseCommand
from django.db import transaction

from core.activity.audit import audit_context, created_changes, log_bulk, not_yet_logged
from core.archive import TournamentArchived, lock_tournament
from core.models import Tournament
from soccer.models import ScheduleTemplate

_PREVIEW = 20


class Command(BaseCommand):
    help = "Report (and optionally repair) Tournaments missing a ScheduleTemplate."

    def add_arguments(self, parser):
        parser.add_argument(
            "--repair",
            action="store_true",
            help="Create a defaults-bearing ScheduleTemplate for each orphaned tournament "
            "(archived tournaments are skipped unless --force).",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="With --repair: also write to archived tournaments.",
        )

    def handle(self, *args, repair: bool = False, force: bool = False, **options):
        orphans = Tournament.objects.filter(schedule_template__isnull=True)
        skipped: list[tuple[int, str]] = []
        if repair and not force:
            skipped = list(
                orphans.filter(is_archived=True).order_by("pk").values_list("pk", "slug")
            )
            orphans = orphans.filter(is_archived=False)
        orphan_ids = list(orphans.order_by("pk").values_list("pk", flat=True))
        if not orphan_ids:
            self.stdout.write(self.style.SUCCESS("No orphans — all tournaments have a template."))
        elif repair:
            with audit_context(additional_data={"source": "cli"}), transaction.atomic():
                repair_ids = []
                for pk in orphan_ids:
                    try:
                        lock_tournament(pk, refuse_archived=not force)
                    except TournamentArchived as exc:
                        skipped.append((pk, exc.tournament.slug))
                    else:
                        repair_ids.append(pk)
                orphan_ids = repair_ids
                # ignore_conflicts: a concurrent signal-path insert must not raise; the
                # post-run count is the authoritative answer.
                ScheduleTemplate.objects.bulk_create(
                    [ScheduleTemplate(tournament_id=pk) for pk in orphan_ids],
                    batch_size=500,
                    ignore_conflicts=True,
                )
                # ignore_conflicts leaves pks unset: re-read, skipping rows a racing save logged.
                repaired_qs = ScheduleTemplate.objects.filter(tournament_id__in=orphan_ids)
                log_bulk(
                    not_yet_logged(repaired_qs),
                    action=LogEntry.Action.CREATE,
                    changes_for=created_changes,
                )
            repaired = repaired_qs.count()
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
        if skipped:
            listed = ", ".join(f"{slug} (#{pk})" for pk, slug in skipped[:_PREVIEW])
            self.stdout.write(
                self.style.WARNING(
                    f"Skipped {len(skipped)} archived tournament(s) without a template: {listed}. "
                    "Re-run with --repair --force to write to archived tournaments."
                )
            )
