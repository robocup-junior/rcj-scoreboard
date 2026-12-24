"""A region's bylaws: the settings the tool acts on, and the text generated from them."""

from django.conf import settings
from django.db import models

from regional.models.region import Region

USER = settings.AUTH_USER_MODEL


class BylawsVersion(models.Model):
    """One version of a region's bylaws.

    A version is proposed together with a motion (``Election.bylaws``) and comes into force only
    when the board passes it; nobody edits the bylaws in force. Until a region has adopted a
    version, the Federation's defaults apply (``regional.bylaws.template.DEFAULTS``).
    """

    class State(models.TextChoices):
        PROPOSED = "proposed", "Proposed"
        ADOPTED = "adopted", "Adopted"
        REJECTED = "rejected", "Not adopted"

    region = models.ForeignKey(Region, on_delete=models.CASCADE, related_name="bylaws")
    number = models.PositiveIntegerField()
    settings = models.JSONField()
    text = models.TextField()
    state = models.CharField(max_length=10, choices=State.choices, default=State.PROPOSED)
    proposed_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    adopted_on = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["-number"]
        constraints = [
            models.UniqueConstraint(fields=["region", "number"], name="regional_bylaws_number"),
        ]

    def __str__(self):
        return f"{self.region} bylaws, version {self.number}"
