"""Hand-entered award criteria (#402): interview, sportsmanship and community scores."""

from django.db import models


class AwardScore(models.Model):
    """One team's score for one hand-scored award criterion. The criteria are part of the
    plain sum of the soccer award ranking (``soccer.award_ranking``); the entry screen is a
    follow-up, until then they are edited in the admin."""

    class Criterion(models.TextChoices):
        INTERVIEW = "interview", "Interview"
        SPORTSMANSHIP = "sportsmanship", "Sportsmanship"
        COMMUNITY = "community", "Community and documentation"

    #: The published maximum of each criterion (2026 RCJ rubric); a guide, not enforced.
    MAXIMUM = {"interview": 5, "sportsmanship": 3, "community": 5}

    team = models.ForeignKey("core.Team", on_delete=models.CASCADE, related_name="award_scores")
    criterion = models.CharField(max_length=16, choices=Criterion.choices)
    points = models.DecimalField(max_digits=6, decimal_places=2, default=0)

    class Meta:
        ordering = ["team", "criterion"]
        constraints = [
            models.UniqueConstraint(fields=["team", "criterion"], name="soccer_awardscore_unique")
        ]

    def __str__(self):
        return f"{self.team} {self.get_criterion_display()}: {self.points}"
