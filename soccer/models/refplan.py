"""Settings of the referee planner (#382), one row per tournament, created when first needed."""

from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from core.models import Tournament
from soccer.models.referee import EXPERIENCED_LEVEL, VERY_EXPERIENCED_LEVEL


def _weight(default, label, help_text):
    return models.PositiveIntegerField(
        default=default,
        validators=[MaxValueValidator(10_000_000)],
        verbose_name=label,
        help_text=help_text,
    )


class RefereePlanSettings(models.Model):
    """What the referee planner optimises for. Weights are guesses, to be tuned on real events.

    A bigger weight matters more. The coverage weight is far above the others, so the planner
    only leaves a match understaffed when no plan can staff it.
    """

    tournament = models.OneToOneField(
        Tournament, on_delete=models.CASCADE, related_name="referee_plan_settings"
    )
    experienced_threshold = models.DecimalField(
        max_digits=3,
        decimal_places=1,
        default=EXPERIENCED_LEVEL,
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("5"))],
        help_text="From this experience level a referee counts as experienced.",
    )
    very_experienced_threshold = models.DecimalField(
        max_digits=3,
        decimal_places=1,
        default=VERY_EXPERIENCED_LEVEL,
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("5"))],
        help_text="From this experience level a referee counts as very experienced.",
    )
    w_coverage = _weight(1_000_000, "Staff every match", "Penalty per missing referee.")
    w_experienced = _weight(1_000, "An experienced referee per match", "Penalty per match without.")
    w_importance_grade = _weight(
        100, "Experience to important matches", "Reward for experience on important matches."
    )
    w_importance_extra = _weight(
        50, "More referees on important matches", "Reward per extra referee, by importance."
    )
    w_composition = _weight(
        300, "Best mix on the best matches", "Reward for the preferred mix of experience."
    )
    w_workload = _weight(200, "Even match counts", "Penalty per match away from an even share.")
    w_lunch = _weight(
        50, "Lunch break", "Reward when a referee has a free slot in the lunch window."
    )
    w_long_run = _weight(30, "No long runs", "Penalty for long runs of back-to-back matches.")
    w_preference = _weight(
        100,
        "Leagues referees want",
        "Penalty per assignment to a league the referee can do but did not say they want.",
    )
    w_stability = _weight(10, "Keep the current plan", "Penalty per unpinned assignment moved.")
    time_limit_seconds = models.PositiveSmallIntegerField(
        default=10,
        validators=[MinValueValidator(1), MaxValueValidator(20)],
        help_text="How long the planner may search (1 to 20 seconds).",
    )

    class Meta:
        verbose_name = "referee plan settings"
        verbose_name_plural = "referee plan settings"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(time_limit_seconds__gte=1, time_limit_seconds__lte=20),
                name="soccer_refplansettings_time_limit_range",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    experienced_threshold__lte=models.F("very_experienced_threshold")
                ),
                name="soccer_refplansettings_thresholds_ordered",
            ),
        ]

    def __str__(self):
        return f"Referee plan settings ({self.tournament})"

    @classmethod
    def for_tournament(cls, tournament) -> RefereePlanSettings:
        """The tournament's settings, created with the defaults on first use."""
        settings, _ = cls.objects.get_or_create(tournament=tournament)
        return settings


class RefereePlanDraft(models.Model):
    """A proposal of the referee planner: not tournament data, so not audited.

    ``result`` holds the proposed rows, the score breakdown, per-referee stats and the
    understaffed list. ``input_fingerprint`` is the hash of the snapshot it was solved from.
    The last few drafts per tournament are kept.
    """

    class Mode(models.TextChoices):
        FILL = "fill", "Fill gaps"
        REPLAN = "replan", "Re-plan unpinned"

    KEEP = 5

    tournament = models.ForeignKey(
        Tournament, on_delete=models.CASCADE, related_name="referee_plan_drafts"
    )
    created_by = models.ForeignKey(
        "core.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    scope = models.JSONField(default=dict)
    mode = models.CharField(max_length=8, choices=Mode.choices, default=Mode.FILL)
    input_fingerprint = models.CharField(max_length=64)
    result = models.JSONField(default=dict)
    solver_status = models.CharField(max_length=16, blank=True, default="")

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"Referee plan draft {self.pk} ({self.tournament})"
