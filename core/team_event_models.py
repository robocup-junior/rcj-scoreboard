"""Calendar events: one model for everything on the calendar that is not a game (#435, #388).

An event has a time, a place, a kind (interview, briefing, lunch, blocked period, ...) and a
**scope**: who it is for. The scope is any combination of disciplines, leagues, single teams
and groups of teams; nothing selected means the whole competition. It replaces the two old
kinds of event (the day-level ``EventBlock`` and the team-bound ``TeamEvent``). The class keeps
the name ``TeamEvent`` (and its table) so the history of the chain's migrations stays intact.

Warnings follow the scope: an event warns (amber, soft) for the matches of the teams in its
scope that overlap it, unless it is "info only". The venue-level kinds (blocked period, soft
block, lunch window, info note) are about the venue's day rather than about teams: they
keep their league-wide behaviour in auto-place and never invite or notify anyone.

Hosts and committees write events through ``core.team_events``, which takes the tournament
lock; the model only holds the rules that hold for every row.
"""

import threading

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.signals import m2m_changed, post_delete, pre_delete
from django.dispatch import receiver

from core.models import Field, League, Team, Tournament
from core.visibility import Visibility

KIND_VALUES = [
    "interview",
    "technical_challenge",
    "presentation",
    "recap",
    "award",
    "ceremony",
    "briefing",
    "other",
    "blocked",
    "lunch",
    "soft",
    "info",
]
#: Kinds about the venue's day, not about teams: they keep their league-wide behaviour in
#: auto-place (``core.team_events.venue_blocks``), never invite or notify anyone, and warn
#: nobody on their own.
VENUE_KINDS = frozenset({"blocked", "lunch", "soft", "info"})


#: Labels any calendar item can carry (CONCEPT3-1 a). ``avoid``: auto-place puts nothing here.
#: ``try_to_avoid``: placed here only with a warning. An item with both counts as ``avoid``.
AVOID = "avoid"
TRY_TO_AVOID = "try_to_avoid"
LABEL_VALUES = (AVOID, TRY_TO_AVOID)
#: The two old categories are presets: creating one sets its label (the user may untick it).
KIND_PRESET_LABELS = {"blocked": AVOID, "soft": TRY_TO_AVOID}


class TeamEvent(models.Model):
    # The shared two-level vocabulary (core.visibility): internal or published.
    Visibility = Visibility

    class Kind(models.TextChoices):
        INTERVIEW = "interview", "Interview"
        TECHNICAL_CHALLENGE = "technical_challenge", "Technical challenge"
        PRESENTATION = "presentation", "Presentation"
        RECAP = "recap", "Recap"
        AWARD = "award", "Award ceremony"
        CEREMONY = "ceremony", "Ceremony"
        BRIEFING = "briefing", "Briefing"
        OTHER = "other", "Other"
        # The venue-level kinds (the old event blocks).
        BLOCKED = "blocked", "Avoid"
        LUNCH = "lunch", "Lunch (soft window)"
        SOFT = "soft", "Try to avoid"
        INFO = "info", "Note (no effect)"

    class GridAfter(models.TextChoices):
        RESTART = "restart", "Restart the grid at the end of the block"
        KEEP = "keep", "Keep the day's rhythm"
        CUSTOM = "custom", "Restart the grid at a time I choose"

    class Discipline(models.TextChoices):
        # Listed in this order everywhere (forms, filters, the scope picker).
        RESCUE = "rescue", "Rescue"
        ONSTAGE = "onstage", "OnStage"
        SOCCER = "soccer", "Soccer"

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
    # The scope. Any combination; all three empty means the whole competition.
    disciplines = models.CharField(
        max_length=40,
        blank=True,
        default="",
        help_text="Comma-separated Discipline values: every team of the leagues of these "
        "disciplines.",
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
        help_text="One team, or a group of teams, besides the scope above.",
    )
    labels = models.JSONField(
        default=list,
        blank=True,
        help_text="Avoid (nothing is placed here) and Try to avoid (placed only with a warning).",
    )
    info_only = models.BooleanField(
        default=False,
        help_text="Info only: the event never warns and auto-place ignores it.",
    )
    grid_after = models.CharField(
        max_length=10,
        choices=GridAfter.choices,
        blank=True,
        default="",
        help_text="Items labelled Avoid only: where the slot grid continues once the block ends.",
    )
    custom_start = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Where the grid restarts. Only with a custom restart.",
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

    #: Set by the writer when the labels were chosen, so a preset category does not add its own.
    labels_chosen = False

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
                condition=models.Q(kind__in=KIND_VALUES),
                name="core_teamevent_kind_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(grid_after__in=["", "restart", "keep", "custom"]),
                name="core_teamevent_grid_after_valid",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        grid_after="custom",
                        custom_start__isnull=False,
                        custom_start__gte=models.F("ends_at"),
                    )
                    | (models.Q(custom_start__isnull=True) & ~models.Q(grid_after="custom"))
                ),
                name="core_teamevent_custom_start_when_custom",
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

    def save(self, *args, **kwargs):
        self.apply_preset_labels()
        super().save(*args, **kwargs)

    def apply_preset_labels(self):
        """A new item of an old category (Avoid, Try to avoid) gets its label, unless the
        labels were chosen."""
        if self._state.adding and not self.labels and not self.labels_chosen:
            preset = KIND_PRESET_LABELS.get(self.kind)
            if preset:
                self.labels = [preset]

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

    # --- Scope -------------------------------------------------------------------------

    @property
    def discipline_list(self) -> list[str]:
        return [d for d in self.disciplines.split(",") if d]

    @property
    def is_avoid(self) -> bool:
        return AVOID in (self.labels or ())

    @property
    def is_try_to_avoid(self) -> bool:
        """Try to avoid, and not also Avoid (which is the stricter one)."""
        return TRY_TO_AVOID in (self.labels or ()) and not self.is_avoid

    @property
    def is_venue(self) -> bool:
        return self.kind in VENUE_KINDS

    @property
    def warns(self) -> bool:
        """Does the event warn (and does auto-place avoid it) for its teams' matches? Venue
        kinds have their own league-wide handling; "info only" never warns."""
        return not self.info_only and not self.is_venue

    @property
    def is_competition_wide(self) -> bool:
        """Nothing selected: the whole competition. Reads the prefetch cache when there is one."""
        return not (self.disciplines or self.leagues.all() or self.teams.all())

    def clean(self):
        super().clean()
        errors = {}
        known = {d.value for d in self.Discipline}
        if any(d not in known for d in self.discipline_list):
            errors["disciplines"] = "Unknown discipline."
        if any(label not in LABEL_VALUES for label in self.labels):
            errors["labels"] = "Unknown label."
        if self.is_avoid:
            if not self.grid_after:
                errors["grid_after"] = "Choose where the grid continues after this block."
        elif self.grid_after:
            errors["grid_after"] = "Only items labelled Avoid have a grid restart."
        if self.grid_after == self.GridAfter.CUSTOM:
            if self.custom_start is None:
                errors["custom_start"] = "Enter the time the grid restarts."
            elif self.ends_at and self.custom_start < self.ends_at:
                errors["custom_start"] = "The grid cannot restart before the block ends."
        elif self.custom_start is not None:
            errors["custom_start"] = "Only a custom restart has a start time."
        if errors:
            raise ValidationError(errors)


@receiver(m2m_changed, sender=TeamEvent.leagues.through)
def _validate_event_leagues(sender, instance, action, pk_set, reverse, **kwargs):
    if action != "pre_add" or not pk_set or reverse:
        return
    outside = League.objects.filter(pk__in=pk_set).exclude(tournament_id=instance.tournament_id)
    if outside.exists():
        names = ", ".join(sorted(lg.name for lg in outside))
        raise ValueError(f"Cannot scope an event to leagues of another tournament: {names}")


_pending = threading.local()


def _remember_events_scoped_to(**scope):
    """Before a league or team goes: note the events that name it (and have no discipline).

    Django sends every ``pre_delete`` before any row is removed, so the scope cannot be judged
    here: an event for teams {a, b} still sees the other team while each is being deleted."""
    pks = set(TeamEvent.objects.filter(disciplines="", **scope).values_list("pk", flat=True))
    if pks:
        _pending.pks = getattr(_pending, "pks", set()) | pks


def _sweep_emptied_events(final: bool):
    """After the rows are gone: an event whose whole scope went with them goes too, instead of
    widening into an event for the whole competition. A pass after a team keeps the events that
    still name a league (its row may go later in the same cascade); a league ends the cascade."""
    pks = getattr(_pending, "pks", None)
    if not pks:
        return
    keep = set()
    for event in TeamEvent.objects.filter(pk__in=pks).prefetch_related("leagues", "teams"):
        if event.disciplines:
            continue
        if event.is_competition_wide:
            event.delete()
        elif not final and event.leagues.all():
            keep.add(event.pk)
    _pending.pks = keep


@receiver(pre_delete, sender=League)
def _note_events_of_a_deleted_league(sender, instance, **kwargs):
    _remember_events_scoped_to(leagues=instance)


@receiver(pre_delete, sender=Team)
def _note_events_of_a_deleted_team(sender, instance, **kwargs):
    _remember_events_scoped_to(teams=instance)


@receiver(post_delete, sender=Team)
def _sweep_after_a_deleted_team(sender, instance, **kwargs):
    _sweep_emptied_events(final=False)


@receiver(post_delete, sender=League)
def _sweep_after_a_deleted_league(sender, instance, **kwargs):
    _sweep_emptied_events(final=True)
