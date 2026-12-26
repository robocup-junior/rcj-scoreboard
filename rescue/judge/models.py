"""Judge screens: each Rescue run stage's own copy of its judge screen, the site library of
templates it starts from, and the signatures of a run (spec Round 12: D107, D109, D115)."""

from auditlog.context import auditlog_value
from django.conf import settings
from django.db import models
from django.utils import timezone

from rescue.rules.models import RescueRuleSet


class RescueJudgeScreenTemplate(models.Model):
    """A judge screen the site ships or a site admin made (site library, like a rule set's library
    row), or one a tournament saved from a stage's screen (its own template, offered on that
    tournament's stages of the same league type). Its links are empty: they are filled when a stage
    copies it (:func:`rescue.judge.screen.link`)."""

    #: NULL: the site library (as the rule set library's rows). Set: this tournament's own template.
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
            models.UniqueConstraint(
                fields=["name"],
                condition=models.Q(tournament__isnull=True),
                name="rescue_judge_template_name_uniq",
            ),
            models.UniqueConstraint(
                fields=["tournament", "name"], name="rescue_judge_template_tournament_name_uniq"
            ),
        ]

    def __str__(self):
        return self.name


class RescueJudgeScreen(models.Model):
    """One stage's judge screen: the presentation only (its blocks and groups, where each sits on
    each page and device, their labels, links and kinds). What changes a score stays on the rule
    set (spec D108)."""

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


class LiveSignatures(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(withdrawn_at__isnull=True)


class RunSignature(models.Model):
    """The judge's or the captain's signature of a run (one live row per role). Kept out of the run's
    judge log so lists, rankings and re-scores never load the images. A signature that is taken back
    (the captain's removed, the run reset or reopened) is withdrawn, not deleted: ``objects`` shows the
    live rows only, ``every`` all of them."""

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
    #: The score and run time the captain signed (None for the judge).
    score = models.IntegerField(null=True, blank=True)
    time_seconds = models.PositiveIntegerField(null=True, blank=True)
    #: When, by whom and why the signature was taken back; ``withdrawn_at`` is None while it holds.
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    withdrawn_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    withdrawn_reason = models.TextField(blank=True)

    objects = LiveSignatures()
    every = models.Manager()  # noqa: DJ012 (a second manager, not a field)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["run", "role"],
                condition=models.Q(withdrawn_at__isnull=True),
                name="rescue_run_signature_role_uniq",
            )
        ]

    def __str__(self):
        return f"{self.run}: {self.role}"

    @classmethod
    def withdraw(cls, run, reason: str, by=None, role: str | None = None) -> None:
        """Take back every live signature of ``run`` (only ``role``'s when given), keeping the rows with who and why. ``by`` is the
        user doing it, else the one the audit context names (a staff status change)."""
        by = by or _actor()
        now = timezone.now()
        rows = cls.objects.filter(run=run)
        for row in rows.filter(role=role) if role else rows:
            row.withdrawn_at, row.withdrawn_by, row.withdrawn_reason = now, by, reason
            row.save(update_fields=["withdrawn_at", "withdrawn_by", "withdrawn_reason"])


def _actor():
    """The signed-in user the audit context holds, or None."""
    from django.contrib.auth import get_user_model

    from core.activity.audit import _is_live

    context = auditlog_value.get(None)
    actor = context.get("actor") if _is_live(context) else None
    return actor if isinstance(actor, get_user_model()) and actor.pk else None
