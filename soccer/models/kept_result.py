"""Results that the referee app sent and the site refused, kept for the Soccer committee."""

from django.conf import settings
from django.db import models

from soccer.models.match import Match


# The migration that adds this model imports it, so it keeps its name and place.
def _clear_link(collector, field, sub_objs, using):
    """``SET_NULL``, except on the results that the same delete removes with their match: the
    link of such a row would be cleared just before the row goes, and nothing would log it."""
    going = [match.pk for match in collector.data.get(Match, ())]
    models.SET_NULL(collector, field, list(sub_objs.exclude(match_id__in=going)), using)


#: ``core.activity.audit`` logs what this clears, as it does for ``SET_NULL``.
_clear_link.clears_link = True


class KeptResult(models.Model):
    """One submission of a match's referee app link that did not become the official result.

    ``soccer.services.kept_results`` writes and decides them. The match takes its rows with it:
    without the match there is nothing to compare with or to save them to. The link and the
    accounts do not: deleting the referee's account deletes the link, and the result stays.
    """

    class Why(models.TextChoices):
        HAS_RESULT = "has_result", "The match already had a result."
        CLOSED = "closed", "The match was cancelled or forfeited."
        CHANGED = "changed", "The match was changed after the referee opened it in the app."
        LINK_USED = "link_used", "The link had already been used for a result."
        LINK_EXPIRED = "link_expired", "The link had expired."
        DRAW = "draw", "A knockout match needs a winner."
        INVALID = "invalid", "The match could not take this result."

    class State(models.TextChoices):
        WAITING = "waiting", "Waits for a decision"
        #: The same link sent another result later: that one counts.
        EARLIER = "earlier", "Sent earlier"
        #: Equal to the official score, when it came or once somebody entered it: nobody is asked.
        SAME = "same", "Same score as the saved result"
        USED = "used", "Used"
        SET_ASIDE = "set_aside", "Not used"

    match = models.ForeignKey("soccer.Match", on_delete=models.CASCADE, related_name="kept_results")
    token = models.ForeignKey(
        "soccer.MatchCapabilityToken",
        null=True,
        on_delete=_clear_link,
        related_name="kept_results",
    )
    idempotency_key = models.CharField(max_length=128)
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    #: Whose goals they are: the teams the match had when the result came.
    home_team = models.ForeignKey(
        "core.Team", null=True, on_delete=models.SET_NULL, related_name="+"
    )
    away_team = models.ForeignKey(
        "core.Team", null=True, on_delete=models.SET_NULL, related_name="+"
    )
    #: A team of the match was changed after the link was made: the phone may have shown the old
    #: one, so nobody knows whose goals they are.
    teams_changed = models.BooleanField(default=False)
    home_goals = models.PositiveIntegerField()
    away_goals = models.PositiveIntegerField()
    comment = models.TextField(blank=True, default="")
    #: Ids of the league's teams that the comment is about (``comment_teams`` in the API).
    comment_team_ids = models.JSONField(blank=True, default=list)
    home_confirmed = models.BooleanField(default=False)
    away_confirmed = models.BooleanField(default=False)
    #: The phone's own clock when the referee pressed Send; most app versions leave it out.
    device_submitted_at = models.DateTimeField(null=True, blank=True)
    received_at = models.DateTimeField(auto_now_add=True)
    why = models.CharField(max_length=20, choices=Why.choices)
    state = models.CharField(max_length=10, choices=State.choices, default=State.WAITING)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("pk",)
        constraints = [
            models.UniqueConstraint(
                fields=["token", "idempotency_key"], name="soccer_keptresult_token_key_uniq"
            )
        ]

    def __str__(self):
        return f"The result {self.score} sent for {self.match}"

    @property
    def score(self) -> str:
        return f"{self.home_goals}:{self.away_goals}"
