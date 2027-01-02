"""Remove private travel evidence before rolling back to a release that cannot manage it."""

import re
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.activity.audit import audit_context
from core.archive import lock_tournament
from core.people.accommodation_archive import delete_proofs
from core.people.accommodation_models import AccommodationRequest, ProofFile


def _remaining_files():
    # The proof storage owns this prefix. Do not follow links or touch other media.
    root = Path(settings.MEDIA_ROOT) / "accommodation"
    if root.is_symlink():
        raise CommandError("Refusing to follow a link at the proof directory.")
    if not root.exists():
        if ProofFile.objects.exists():
            raise CommandError("Proof directory missing. Check the media volume before rollback.")
        return
    for folder in root.iterdir():
        if folder.is_symlink() or not folder.name.isdecimal() or not folder.is_dir():
            raise CommandError("Unexpected entry in the proof directory. Check it before rollback.")
        for path in folder.iterdir():
            if path.is_symlink() or not path.is_file() or not re.match(r"[0-9a-f]{32}-", path.name):
                raise CommandError("Unexpected entry in a tournament's proof directory.")
            yield path


class Command(BaseCommand):
    help = "With writes paused, remove all travel proofs before rollback. Dry run unless --apply."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Permanently erase travel proofs.")

    def handle(self, *args, apply=False, **options):
        count = sum(1 for _ in _remaining_files())
        if not apply:
            self.stdout.write(f"Dry run: would remove {count} files and all proof links and notes.")
            return

        # Commit before checking storage: ProofFile's post_delete cleanup runs on commit.
        with (
            transaction.atomic(durable=True),
            audit_context(actor=None, additional_data={"operation": "accommodation_rollback"}),
        ):
            tournaments = (
                AccommodationRequest.objects.order_by("person__tournament_id")
                .values_list("person__tournament_id", flat=True)
                .distinct()
            )
            removed = sum(
                delete_proofs(lock_tournament(pk, refuse_archived=False)) for pk in tournaments
            )
        if ProofFile.objects.exists():
            raise CommandError("New proofs appeared. Stop writers and run the command again.")
        # Also remove orphans from earlier failed storage deletions, even on a retry.
        for path in _remaining_files():
            if ProofFile.objects.filter(
                file=path.relative_to(settings.MEDIA_ROOT).as_posix()
            ).exists():
                raise CommandError("New proofs appeared. Stop writers and run the command again.")
            path.unlink()
        self.stdout.write(f"Removed proof of travel from {removed} bookings. Kept the bookings.")
