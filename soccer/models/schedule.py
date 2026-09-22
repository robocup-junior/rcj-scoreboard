"""Venue availability windows and per-tournament scheduling defaults."""

import datetime

from django.core.validators import MinValueValidator
from django.db import models
from django.db.models.signals import post_save
from django.dispatch import receiver

from core.models import Tournament


class VenueAvailability(models.Model):
    """Naive times on ``date``, interpreted in the tournament's timezone; several per day allowed."""

    venue = models.ForeignKey(
        "core.Venue",
        on_delete=models.CASCADE,
        related_name="availability",
    )
    date = models.DateField()
    starts_at = models.TimeField()
    ends_at = models.TimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["venue", "date", "starts_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")),
                name="soccer_venueavailability_ends_after_start",
            ),
        ]
        indexes = [
            models.Index(
                fields=["venue", "date"],
                name="soccer_venueavail_venue_date",
            ),
        ]

    def __str__(self):
        return f"{self.venue} {self.date} {self.starts_at}-{self.ends_at}"


class ScheduleTemplate(models.Model):
    """Per-tournament scheduling defaults, auto-created with the Tournament."""

    DEFAULT_MATCH_DURATION = datetime.timedelta(minutes=25)
    DEFAULT_BREAK = datetime.timedelta(minutes=5)
    MIN_MATCH_DURATION = datetime.timedelta(seconds=1)
    MIN_BREAK = datetime.timedelta(0)

    tournament = models.OneToOneField(
        Tournament,
        on_delete=models.CASCADE,
        related_name="schedule_template",
    )
    default_match_duration = models.DurationField(
        default=DEFAULT_MATCH_DURATION,
        validators=[MinValueValidator(MIN_MATCH_DURATION)],
    )
    break_between_matches = models.DurationField(
        default=DEFAULT_BREAK,
        validators=[MinValueValidator(MIN_BREAK)],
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
                condition=models.Q(default_match_duration__gt=datetime.timedelta(0)),
                name="soccer_scheduletemplate_match_duration_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(break_between_matches__gte=datetime.timedelta(0)),
                name="soccer_scheduletemplate_break_non_negative",
            ),
        ]

    def __str__(self) -> str:
        return f"ScheduleTemplate({self.tournament})"


@receiver(
    post_save,
    sender=Tournament,
    dispatch_uid="soccer.create_schedule_template",
)
def _ensure_schedule_template(sender, instance, created, raw=False, **kwargs):
    """Skipped for ``loaddata`` (``raw``) so fixtures may carry their own template row."""
    if raw or not created:
        return
    ScheduleTemplate.objects.get_or_create(tournament=instance)
