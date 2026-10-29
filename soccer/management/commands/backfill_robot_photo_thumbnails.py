"""Make display thumbnails for robot photos uploaded before thumbnails existed."""

from django.core.management.base import BaseCommand, CommandError

from soccer.inspection_photos import make_thumbnail
from soccer.models import RobotPhoto


class Command(BaseCommand):
    help = (
        "Create the thumbnail of every robot photo that has none. Safe to re-run: photos "
        "with a thumbnail are skipped. The originals are never changed."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true", help="List how many photos would get a thumbnail."
        )

    def handle(self, *args, dry_run=False, **options):
        pending = RobotPhoto.objects.filter(thumbnail="").select_related(
            "robot__team__league__tournament"
        )
        made = failed = 0
        for photo in pending.order_by("pk"):
            if dry_run:
                made += 1
                continue
            try:
                with photo.image.open("rb") as original:
                    thumb = make_thumbnail(original)
                photo.thumbnail.save(thumb.name, thumb, save=False)
                # Per-row save with update_fields so the change is logged.
                photo.save(update_fields=["thumbnail"])
            except (OSError, ValueError, SyntaxError) as exc:
                failed += 1
                self.stderr.write(f"Photo {photo.pk}: no thumbnail ({exc})")
                continue
            made += 1
        verb = "Would create" if dry_run else "Created"
        self.stdout.write(f"{verb} {made} thumbnail(s); {failed} failed.")
        if failed:
            raise CommandError(f"{failed} photo(s) could not be processed.")
