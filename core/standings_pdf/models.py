"""One reusable sheet of tournament artwork, independent of the standings on it."""

from django.db import models


class StandingsTemplate(models.Model):
    tournament = models.OneToOneField("core.Tournament", on_delete=models.CASCADE)
    filename = models.CharField(max_length=255)
    # Store only the rendered page, never the source PDF or its interactive elements.
    background = models.BinaryField()
    box = models.JSONField(help_text="Left, top, width and height in percent of the page.")
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.filename
