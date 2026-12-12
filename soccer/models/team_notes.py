"""A manager's decision about one team in a result comment."""

from django.conf import settings
from django.db import models

from core.models import Team
from inspection.models import InspectionCondition
from soccer.models.match import Match


class MatchNoteReview(models.Model):
    """No note and no condition is an explicit decision to carry nothing forward."""

    match = models.ForeignKey(Match, on_delete=models.CASCADE, related_name="note_reviews")
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="+")
    reviewed_comment = models.TextField()
    note = models.TextField(blank=True)
    condition = models.ForeignKey(
        InspectionCondition, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    reviewed_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["match", "team"], name="soccer_note_review_per_team"),
        ]

    def __str__(self):
        return f"{self.match.label} · {self.team}"
