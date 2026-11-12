"""Re-tag old Activity entries up to the current tag version (#399, D-ACT-2)."""

from django.core.management.base import BaseCommand, CommandError

from core.activity_backfill import Report, batches, pending, retag_batch
from core.activity_tags import TAG_VERSION
from core.models import Tournament


class Command(BaseCommand):
    help = (
        "Bring Activity entries written under an older tag version (or before tags) up to "
        f"version {TAG_VERSION}, with the same rules a new entry gets. Dry run unless --apply. "
        "Safe to re-run: only entries below the current version are touched. Also works on "
        "archived tournaments: it changes log entries only."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply", action="store_true", help="Write the tags (default: dry run)."
        )
        parser.add_argument("--tournament", help="Only this tournament (slug or id).")
        parser.add_argument("--batch", type=int, default=1000, help="Entries per batch (1000).")

    def handle(self, *args, apply=False, tournament=None, batch=1000, **options):
        if batch < 1:
            raise CommandError("--batch must be at least 1")
        tournament_id = self._tournament_id(tournament) if tournament else None
        entries = pending(tournament_id=tournament_id)
        todo = entries.count()
        verb = "Re-tagging" if apply else "Dry run: would re-tag"
        self.stdout.write(f"{verb} {todo} entr(ies) below tag version {TAG_VERSION}.")
        report = Report()
        for done, chunk in enumerate(batches(entries, batch), start=1):
            retag_batch(chunk, report, apply=apply)
            if apply:
                self.stdout.write(f"  batch {done}: {len(chunk)} entries")
        done = "Re-tagged" if apply else "Would re-tag"
        self.stdout.write(f"{done} {report.total} entr(ies).")
        for label, count in sorted(report.tagged.items()):
            self.stdout.write(f"  {label}: {count}")
        for label, count in sorted(report.unresolved.items()):
            self.stdout.write(
                f"  {label}: {count} with a league, team or other id that could not be found"
            )
        for label, count in sorted(report.skipped.items()):
            self.stdout.write(f"  {label}: {count} skipped (no tag rules for this model)")
        if not apply and report.total:
            self.stdout.write("Nothing written. Run again with --apply.")

    def _tournament_id(self, value: str) -> int:
        query = {"pk": int(value)} if value.isdigit() else {"slug": value}
        try:
            return Tournament.objects.values_list("pk", flat=True).get(**query)
        except Tournament.DoesNotExist:
            raise CommandError(f"No tournament {value!r}") from None
