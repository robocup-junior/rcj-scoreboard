"""Strip EXIF/GPS and other metadata from robot photo originals stored before stripping existed."""

import os
import tempfile
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from soccer.inspection_photos import strip_metadata
from soccer.models import RobotPhoto


class Command(BaseCommand):
    help = (
        "Remove EXIF/GPS/XMP/IPTC/text metadata from every stored robot photo original, "
        "losslessly (pixels are not re-encoded; only the orientation is kept). Safe to "
        "re-run: already-clean files are skipped."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true", help="List how many photos would be rewritten."
        )

    def handle(self, *args, dry_run=False, **options):
        changed = failed = 0
        for photo in RobotPhoto.objects.exclude(image="").order_by("pk"):
            try:
                path = Path(photo.image.path)
                data = path.read_bytes()
                clean = strip_metadata(data)
                if clean == data:
                    continue
                if not dry_run:
                    # Write beside the original, then swap, so a crash never leaves a torn file.
                    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".strip-")
                    with os.fdopen(fd, "wb") as tmp:
                        tmp.write(clean)
                    os.replace(tmp_name, path)
            except (OSError, ValueError, NotImplementedError) as exc:
                failed += 1
                self.stderr.write(f"Photo {photo.pk}: not processed ({exc})")
                continue
            changed += 1
        verb = "Would strip" if dry_run else "Stripped"
        self.stdout.write(f"{verb} {changed} photo(s); {failed} failed.")
        if failed:
            raise CommandError(f"{failed} photo(s) could not be processed.")
