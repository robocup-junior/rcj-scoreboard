"""One reusable sheet of tournament artwork, independent of the standings on it."""

from django.db import models

from core.artwork_files import standings_path


class StandingsTemplate(models.Model):
    tournament = models.OneToOneField("core.Tournament", on_delete=models.CASCADE)
    filename = models.CharField(max_length=255)
    # The rendered page every PDF draws on. Replacing it keeps the old file
    # (``core.artwork_files``). db_default here and on ``original``: the previous release leaves
    # these columns out of its INSERT while a deploy or a rollback runs.
    background = models.FileField(
        upload_to=standings_path,
        max_length=255,
        default="",
        db_default="",
        db_column="background_file",
    )
    # The uploaded PDF, only ever offered as a download, never rendered again; empty for sheets
    # whose upload was not kept.
    original = models.FileField(
        upload_to=standings_path, max_length=255, blank=True, default="", db_default=""
    )
    # SHA-256 of the rendered page: Activity shows a replaced sheet, and the editor sends the one
    # it showed so a placement never lands on artwork its host did not see.
    digest = models.CharField(max_length=64)
    box = models.JSONField(help_text="Left, top, width and height in percent of the page.")
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.filename
