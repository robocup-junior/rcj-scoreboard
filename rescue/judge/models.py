"""Judge screens: each Rescue run stage's own copy of its judge screen, the site library of
templates it starts from, and the signatures of a run (spec Round 12: D107, D109, D115)."""

from django.db import models

from rescue.rules.models import RescueRuleSet


class RescueJudgeScreenTemplate(models.Model):
    """A judge screen the site ships or a site admin made (site library, like a rule set's library
    row). Its links are empty: they are filled when a stage copies it
    (:func:`rescue.judge.screen.link`)."""

    #: NULL: the site library, which is all there is today (as the rule set library's rows).
    tournament = models.ForeignKey(
        "core.Tournament",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="rescue_judge_screen_templates",
    )
    name = models.CharField(max_length=120)
    league_type = models.CharField(max_length=12, choices=RescueRuleSet.League.choices)
    year = models.PositiveSmallIntegerField()
    variant = models.CharField(max_length=20, blank=True)
    notes = models.TextField(blank=True)
    layout = models.JSONField(default=dict)
    #: Hash of ``layout`` (:func:`rescue.judge.screen.layout_hash`): a stage whose copy came from an
    #: older hash shows "Update available".
    source_hash = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["league_type", "-year", "name"]
        constraints = [
            models.UniqueConstraint(fields=["name"], name="rescue_judge_template_name_uniq")
        ]

    def __str__(self):
        return self.name


class RescueJudgeScreen(models.Model):
    """One stage's judge screen: the presentation only (which elements show where, their labels,
    links and kinds). What changes a score stays on the rule set (spec D108)."""

    stage = models.OneToOneField(
        "core.Stage", on_delete=models.CASCADE, related_name="rescue_judge_screen"
    )
    layout = models.JSONField(default=dict)
    template = models.ForeignKey(
        RescueJudgeScreenTemplate,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="screens",
    )
    #: The template's ``source_hash`` when this copy was made or last updated from it.
    template_hash = models.CharField(max_length=64, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.stage}: judge screen"


class RunSignature(models.Model):
    """The judge's or the captain's signature of a run (one row per role). Kept out of the run's
    judge log so lists, rankings and re-scores never load the images. A removed captain's signature
    is a deleted row."""

    class Role(models.TextChoices):
        JUDGE = "judge", "Judge"
        CAPTAIN = "captain", "Captain"

    run = models.ForeignKey("rescue.RescueRun", on_delete=models.CASCADE, related_name="signatures")
    role = models.CharField(max_length=8, choices=Role.choices)
    name = models.CharField(max_length=120, blank=True)
    #: The drawn signature as PNG bytes; empty when the name was typed instead.
    image = models.BinaryField(blank=True, default=b"")
    signed_at = models.DateTimeField()
    #: The captain's answer (None for the judge, or when the captain cannot sign).
    agrees = models.BooleanField(null=True, blank=True)
    comment = models.TextField(blank=True)
    cannot_sign_reason = models.CharField(max_length=300, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["run", "role"], name="rescue_run_signature_role_uniq")
        ]

    def __str__(self):
        return f"{self.run}: {self.role}"
