"""Venue availability windows and per-tournament scheduling defaults."""

import datetime

from django.core.validators import (
    MinValueValidator,
)
from django.db import models
from django.db.models.signals import post_save
from django.dispatch import receiver

from core.models import Tournament


class VenueAvailability(models.Model):
    """One availability window for a venue on a specific date.

    Multiple windows per (venue, date) are allowed (e.g. a morning/
    afternoon split around a lunch break). ``starts_at`` and
    ``ends_at`` are naive times interpreted in
    ``venue.tournament.timezone`` on the associated ``date`` (parent
    spec §11). Cross-midnight windows are rejected by
    ``ends_at > starts_at``; real cross-midnight cases split into two
    rows on adjacent dates.
    """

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
    """Per-tournament scheduling defaults, auto-created with Tournament.

    ``tournament.schedule_template`` is expected to always exist —
    materialised by ``_ensure_schedule_template`` on Tournament creation
    and by the data-migration back-fill for pre-existing tournaments.
    The ``DEFAULT_*`` class attributes are the single source of truth
    shared with future resolvers (#41 league overrides, #26
    auto-placement) and the :func:`soccer.scheduling.effective_match_duration`
    resolver consumed by :meth:`MatchReferee.clean` (spec §5.2).
    """

    DEFAULT_MATCH_DURATION = datetime.timedelta(minutes=25)
    DEFAULT_BREAK = datetime.timedelta(minutes=5)
    # ``break_between_matches`` is allowed to be zero (back-to-back
    # slots), so its minimum differs from ``default_match_duration``.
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
        # DB-level defence so direct ORM writes (``save()``,
        # ``QuerySet.update``, ``bulk_create``) cannot bypass the
        # MinValueValidator and persist nonsense durations that the
        # scheduling generator (#26) would then trip over.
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
    """Auto-create a ``ScheduleTemplate`` for a new Tournament.

    Skip on ``raw=True`` so ``loaddata`` fixtures can carry their own
    template row without the defaults insert clobbering values or
    tripping the OneToOne unique constraint. ``get_or_create`` keeps
    the signal idempotent against the data-migration back-fill.
    """
    if raw or not created:
        return
    ScheduleTemplate.objects.get_or_create(tournament=instance)
