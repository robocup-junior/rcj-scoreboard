"""Field availability windows and per-tournament scheduling defaults."""

import datetime

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models.signals import post_save
from django.dispatch import receiver

from core.models import Tournament


class FieldAvailability(models.Model):
    """Naive times on ``date``, interpreted in the tournament's timezone; several per day allowed."""

    field = models.ForeignKey("core.Field", on_delete=models.CASCADE, related_name="availability")
    date = models.DateField()
    starts_at = models.TimeField()
    ends_at = models.TimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = "field availability"
        ordering = ["field", "date", "starts_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")),
                name="soccer_fieldavailability_ends_after_start",
            )
        ]
        indexes = [models.Index(fields=["field", "date"], name="soccer_fieldavail_field_date")]

    def __str__(self):
        return f"{self.field} {self.date} {self.starts_at}-{self.ends_at}"


class ScheduleTemplate(models.Model):
    """Per-tournament scheduling defaults, auto-created with the Tournament."""

    tournament = models.OneToOneField(
        Tournament, on_delete=models.CASCADE, related_name="schedule_template"
    )
    default_match_duration = models.DurationField(
        default=datetime.timedelta(minutes=25),
        validators=[MinValueValidator(datetime.timedelta(seconds=1))],
    )
    default_period_duration = models.DurationField(
        default=datetime.timedelta(minutes=10),
        validators=[MinValueValidator(datetime.timedelta(seconds=1))],
    )
    default_half_time_duration = models.DurationField(
        default=datetime.timedelta(minutes=5), validators=[MinValueValidator(datetime.timedelta(0))]
    )
    break_between_matches = models.DurationField(
        default=datetime.timedelta(minutes=5), validators=[MinValueValidator(datetime.timedelta(0))]
    )
    referees_per_match = models.PositiveSmallIntegerField(
        default=1,
        validators=[MaxValueValidator(3)],
        help_text="Referees auto-place assigns to each match (0-3). Zero allows scheduling without referees.",
    )
    autoplace_enabled = models.BooleanField(
        default=True,
        help_text=(
            "When off, auto-placement (#26) does not run for this "
            "tournament — hosts assign slots and referees manually."
        ),
    )

    class Meta:
        verbose_name = "schedule template"
        verbose_name_plural = "schedule templates"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(referees_per_match__lte=3), name="soccer_template_referees_max3"
            ),
            models.CheckConstraint(
                condition=models.Q(default_match_duration__gt=datetime.timedelta(0)),
                name="soccer_scheduletemplate_match_duration_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(default_period_duration__gt=datetime.timedelta(0)),
                name="soccer_scheduletemplate_period_duration_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(default_half_time_duration__gte=datetime.timedelta(0)),
                name="soccer_scheduletemplate_half_time_non_negative",
            ),
            models.CheckConstraint(
                condition=models.expressions.RawSQL(
                    "default_match_duration >= "
                    "(2 * default_period_duration + default_half_time_duration)",
                    params=(),
                    output_field=models.BooleanField(),
                ),
                name="soccer_scheduletemplate_live_clock_fits_slot",
            ),
            models.CheckConstraint(
                condition=models.Q(break_between_matches__gte=datetime.timedelta(0)),
                name="soccer_scheduletemplate_break_non_negative",
            ),
        ]

    def __str__(self) -> str:
        return f"ScheduleTemplate({self.tournament})"

    def clean(self):
        super().clean()
        durations = (
            self.default_match_duration,
            self.default_period_duration,
            self.default_half_time_duration,
        )
        if None in durations:  # field-level validation reports these
            return
        slot, period, half_time = durations
        if period * 2 + half_time > slot:
            message = "Two periods plus half-time must fit within the match duration."
            raise ValidationError(
                {"default_period_duration": message, "default_half_time_duration": message}
            )


class LeagueScheduleOverrides(models.Model):
    """Optional soccer timing overrides. Null values inherit tournament defaults."""

    league = models.OneToOneField(
        "core.League", on_delete=models.CASCADE, related_name="schedule_overrides"
    )
    match_duration = models.DurationField(
        null=True,
        blank=True,
        validators=[MinValueValidator(datetime.timedelta(seconds=1))],
    )
    break_between_matches = models.DurationField(
        null=True,
        blank=True,
        validators=[MinValueValidator(datetime.timedelta(0))],
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(match_duration__isnull=True)
                | models.Q(match_duration__gt=datetime.timedelta(0)),
                name="soccer_league_slot_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(break_between_matches__isnull=True)
                | models.Q(break_between_matches__gte=datetime.timedelta(0)),
                name="soccer_league_break_nonnegative",
            ),
        ]

    def __str__(self):
        return f"Schedule overrides ({self.league})"

    def clean(self):
        super().clean()
        if self.league_id and self.league.league_type != "soccer":
            raise ValidationError({"league": "Scheduling overrides are only for Soccer leagues."})


@receiver(post_save, sender=Tournament, dispatch_uid="soccer.create_schedule_template")
def _ensure_schedule_template(sender, instance, created, raw=False, **kwargs):
    """Skipped for ``loaddata`` (``raw``) so fixtures may carry their own template row."""
    if raw or not created:
        return
    ScheduleTemplate.objects.get_or_create(tournament=instance)
