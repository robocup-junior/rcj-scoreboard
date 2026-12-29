"""Hand-entered award criteria (#402): interview, sportsmanship and community scores."""

from django.db import models
from django.utils.translation import gettext_lazy as _


class AwardScore(models.Model):
    """One team's score for one hand-scored award criterion. The criteria are part of the
    soccer award ranking (``soccer.results.award_ranking``), the inputs of the Typed-in score nodes of
    the league's Overall graph, which also sets each one's highest value; reviewers and the committee
    enter them on the Ranking page's Overall tab."""

    class Criterion(models.TextChoices):
        INTERVIEW = "interview", _("Interview")
        SPORTSMANSHIP = "sportsmanship", _("Sportsmanship")
        COMMUNITY = "community", _("Community and documentation")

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
