"""Team events: interviews, technical challenges, presentations (#435).

A team event is something a team (or a whole league) attends that is not a game: it has a
time, a place and who it is for. It is *not* an ``EventBlock`` (a day-level note with no
teams, #388). Hosts and committees write events through ``core.team_events``, which takes
the tournament lock; the model only holds the rules that hold for every row.
"""

from django.conf import settings
from django.db import models

from core.models import Field, League, Team, Tournament
from core.visibility import Visibility


class TeamEvent(models.Model):
    # The shared two-level vocabulary (core.visibility): internal or published.
    Visibility = Visibility

    class Kind(models.TextChoices):
        INTERVIEW = "interview", "Interview"
        TECHNICAL_CHALLENGE = "technical_challenge", "Technical challenge"
        PRESENTATION = "presentation", "Presentation"
        RECAP = "recap", "Recap"
        AWARD = "award", "Award ceremony"
        OTHER = "other", "Other"

    class Status(models.TextChoices):
        SCHEDULED = "scheduled", "Scheduled"
        CANCELLED = "cancelled", "Cancelled"

    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="team_events")
    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.INTERVIEW)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    place = models.CharField(
        max_length=120,
        blank=True,
        help_text="Free text, e.g. 'Room B'. Leave empty when the event uses a table.",
    )
    field = models.ForeignKey(
        Field,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="team_events",
        help_text="Only for an event that uses a table games are played on: that table is "
        "then busy for the event's time.",
    )
    leagues = models.ManyToManyField(
        League,
        blank=True,
        related_name="team_events",
        help_text="Every team of these leagues is invited, including teams added later.",
    )
    teams = models.ManyToManyField(
        Team,
        blank=True,
        related_name="team_events",
        help_text="Single teams, besides the leagues above.",
    )
    # The people running the event are linked records, so it shows on their own schedule.
    staff_referees = models.ManyToManyField(
        "soccer.Referee",
        blank=True,
        related_name="team_events",
        help_text="Referees running this event. It appears on their schedule.",
    )
    staff_users = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="team_events",
        help_text="Other people with an account who run this event. It appears on their schedule.",
    )
    staff = models.CharField(
        max_length=200,
        blank=True,
        help_text="An extra label for staff only, e.g. 'Jury 2'. Never shown to teams or the public.",
    )
    visibility = models.CharField(
        max_length=10, choices=Visibility.choices, default=Visibility.INTERNAL
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.SCHEDULED)
    reminder_lead_minutes = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Minutes before the start that teams are reminded. Empty: the tournament's default.",
    )
    series = models.CharField(max_length=36, blank=True, db_index=True)
    external_ref = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["starts_at", "id"]
        indexes = [
            models.Index(fields=["tournament", "starts_at"], name="core_teamevent_tourn_start"),
            models.Index(fields=["tournament", "series"], name="core_teamevent_tourn_series"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")),
                name="core_teamevent_ends_after_start",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    kind__in=[
                        "interview",
                        "technical_challenge",
                        "presentation",
                        "recap",
                        "award",
                        "other",
                    ]
                ),
                name="core_teamevent_kind_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(visibility__in=["internal", "published"]),
                name="core_teamevent_visibility_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["scheduled", "cancelled"]),
                name="core_teamevent_status_valid",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.starts_at:%Y-%m-%d %H:%M})"

    @property
    def is_cancelled(self) -> bool:
        return self.status == self.Status.CANCELLED

    @property
    def is_draft(self) -> bool:
        return self.visibility == Visibility.INTERNAL

    @property
    def is_published(self) -> bool:
        return self.visibility == Visibility.PUBLISHED

    @property
    def place_label(self) -> str:
        """Where it is: the free-text place, else the table's name."""
        if self.place:
            return self.place
        return self.field.name if self.field_id else ""
