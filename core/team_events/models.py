"""Calendar events: one model for everything on the calendar that is not a game (#435, #388).

An event has a time, locations (fields or rooms), a kind (interview, briefing, lunch, blocked period, ...) and a
**scope**: who it is for. The scope is any combination of disciplines, leagues, single teams
and groups of teams; nothing selected means the whole competition. It replaces the two old
kinds of event (the day-level ``EventBlock`` and the team-bound ``TeamEvent``). The class keeps
the name ``TeamEvent`` (and its table) so the history of the chain's migrations stays intact.

Warnings follow the scope: an event warns (amber, soft) for the matches of the teams in its
scope that overlap it, unless it is "info only". The venue-level kinds (blocked period, soft
block, lunch window, info note) are about the venue's day rather than about teams: they
keep their league-wide behaviour in auto-place and never invite or notify anyone.

Hosts and committees write events through ``core.team_events.writes``, which takes the tournament
lock; the model only holds the rules that hold for every row.
"""

import datetime
import threading

from auditlog.models import LogEntry
from auditlog.receivers import check_disable
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.signals import m2m_changed, post_delete, pre_delete
from django.dispatch import receiver
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop

from core.activity.audit import created_changes, log_bulk, not_yet_logged
from core.audience_readers import effective as audience_effective
from core.models import Field, League, Team, Tournament

#: Kinds about the venue's day, not about teams: they keep their league-wide behaviour in
#: auto-place (``core.team_events.service.venue_blocks``), never invite or notify anyone, and warn
#: nobody on their own.
VENUE_KINDS = frozenset({"blocked", "lunch", "soft", "info"})


#: Scheduling values (see ``SCHEDULING_VALUES``): ``avoid``: auto-place puts nothing here;
#: ``try``: placed here only with a warning; ``info``: never warns, auto-place ignores it.
AVOID = "avoid"
TRY_TO_AVOID = "try"
INFO = "info"
#: The old Avoid / Try to avoid / Info categories are presets: a new item of one gets its value
#: from its category's ``default_scheduling`` (these seeds when the category row is missing).
KIND_PRESET_SCHEDULING = {"blocked": AVOID, "soft": TRY_TO_AVOID, "info": INFO}

SCHEDULING_VALUES = ("info", "", "try", "avoid")
#: The seat rows of an item (who runs it, with a role): prefetch them wherever many items'
#: publish state or published view is read (``TeamEvent.seat_keys``).
SEAT_ROWS = ("teameventuser_set", "teameventreferee_set")
SCHEDULING_CHOICES = [
    ("info", _("Info only")),
    ("", _("Normal")),
    ("try", _("Try to avoid")),
    ("avoid", _("Avoid")),
]
#: Stored keys, which the category page also shows as words.
WHO_VALUES = (
    gettext_noop("teams"),
    gettext_noop("mentors"),
    gettext_noop("referees"),
    gettext_noop("volunteers"),
)


class EventCategory(models.Model):
    """What sort of calendar item it is (P-C2; AUD-1 a, AUD-2 a, VIS-2 a). Tournament-local rows
    seeded from the old kinds (``core.team_events.categories.ensure``). The ``key`` is what
    ``TeamEvent.kind`` / ``categories`` hold and what reminder rules narrow by; the rest are the
    defaults an item starts from. ``match`` and ``shift`` are built in and not offered on events."""

    tournament = models.ForeignKey(
        Tournament, on_delete=models.CASCADE, related_name="event_categories"
    )
    key = models.SlugField(max_length=40)
    label = models.CharField(max_length=60)
    colour = models.CharField(
        max_length=7, blank=True, verbose_name="color", help_text="#rrggbb; empty: automatic."
    )
    order = models.PositiveSmallIntegerField(default=0)
    built_in = models.BooleanField(default=False)
    default_who = models.JSONField(
        default=dict,
        blank=True,
        help_text="Who an item of this category is for by default, in the audience shape "
        "without ids (core.audience): sections that cover everyone of a kind, and "
        "the contacts.",  # not translated
    )
    default_scheduling = models.CharField(max_length=5, blank=True, default="")
    default_public = models.BooleanField(default=False)
    needs = models.JSONField(
        default=list,
        blank=True,
        help_text='Who an item of this category needs, as [{"role", "label", "count"}] '
        "(core.people.service): the role key, how it is shown, and how many.",  # not translated
    )

    class Meta:
        verbose_name = "calendar item category"  # not translated
        verbose_name_plural = "calendar item categories"  # not translated
        ordering = ["order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "key"], name="core_eventcategory_tourn_key"
            ),
            models.CheckConstraint(
                condition=models.Q(default_scheduling__in=list(SCHEDULING_VALUES)),
                name="core_eventcategory_scheduling_valid",
            ),
        ]

    def __str__(self):
        return self.label

    @property
    def shown(self) -> str:
        """The label for the reader: in their language while it is still the app's own."""
        from core.team_events.categories import shown_name

        return str(shown_name(self.key, self.label))

    @property
    def who(self) -> list[str]:
        """``default_who`` as the category page's ticks (``WHO_VALUES``)."""
        from core.audience import to_who

        return to_who(self.default_who)


class TeamEvent(models.Model):
    class Kind(models.TextChoices):
        # The labels are never shown: a page shows the tournament's category (EventCategory).
        INTERVIEW = "interview", "Interview"  # not translated
        TECHNICAL_CHALLENGE = "technical_challenge", "Technical challenge"  # not translated
        PRESENTATION = "presentation", "Presentation"  # not translated
        RECAP = "recap", "Recap"  # not translated
        AWARD = "award", "Award ceremony"  # not translated
        CEREMONY = "ceremony", "Ceremony"  # not translated
        BRIEFING = "briefing", "Briefing"  # not translated
        OTHER = "other", "Other"  # not translated
        # The venue-level kinds (the old event blocks).
        BLOCKED = "blocked", "Avoid"  # not translated
        LUNCH = "lunch", "Lunch (soft window)"  # not translated
        SOFT = "soft", "Try to avoid"  # not translated
        INFO = "info", "Note (no effect)"  # not translated

    class GridAfter(models.TextChoices):
        RESTART = "restart", _("Restart the grid at the end of the Avoid calendar item")
        KEEP = "keep", _("Keep the day's rhythm")
        CUSTOM = "custom", _("Restart the grid at a time I choose")

    class Discipline(models.TextChoices):
        # Listed in this order everywhere (forms, filters, the scope picker).
        RESCUE = "rescue", "Rescue"  # not translated
        ONSTAGE = "onstage", "OnStage"  # not translated
        SOCCER = "soccer", "Soccer"  # not translated

    class Status(models.TextChoices):
        SCHEDULED = "scheduled", "Scheduled"  # not translated
        CANCELLED = "cancelled", "Cancelled"  # not translated

    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="team_events")
    name = models.CharField(max_length=120)
    #: The key of the first (primary) event category; ``categories`` holds all of them.
    kind = models.CharField(max_length=40, default=Kind.INTERVIEW)
    categories = models.JSONField(
        default=list,
        blank=True,
        help_text="Calendar item category keys, the first decides color and "
        "defaults.",  # not translated
    )
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    fields = models.ManyToManyField(
        Field,
        blank=True,
        related_name="team_events",
        help_text="Locations the calendar item holds (fields or rooms): each is busy for the "
        "calendar item's time.",  # not translated
    )
    # The scope. Any combination; all three empty means the whole competition.
    disciplines = models.CharField(
        max_length=40,
        blank=True,
        default="",
        help_text="Comma-separated Discipline values: every team of the leagues of these "
        "disciplines.",  # not translated
    )
    leagues = models.ManyToManyField(
        League,
        blank=True,
        related_name="team_events",
        help_text="Every team of these leagues is invited, including teams "
        "added later.",  # not translated
    )
    teams = models.ManyToManyField(
        Team,
        blank=True,
        related_name="team_events",
        help_text="One team, or a group of teams, besides the scope above.",  # not translated
    )
    #: Who it is for in the one audience shape (``core.audience``): the source. The scope fields
    #: below are written from it on save and stay as the record of who it named.
    audience = models.JSONField(default=dict, blank=True)
    scheduling = models.CharField(
        max_length=5,
        choices=SCHEDULING_CHOICES,
        blank=True,
        default="",
        help_text="Normal, Try to avoid (scheduled over only with a warning), Avoid (nothing is "
        "scheduled here) or Info only (never warns). The category gives the default.",  # not translated
    )
    grid_after = models.CharField(
        max_length=10,
        choices=GridAfter.choices,
        blank=True,
        default="",
        help_text="Items set to Avoid only: where the slot grid continues once the "
        "block ends.",  # not translated
    )
    custom_start = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Where the grid restarts. Only with a custom restart.",  # not translated
    )
    # The people running the event are linked records, so it shows on their own schedule. Each
    # link carries the person's role on the item (core.people.seats); "" is a named person without a
    # seat (shown as Staff).
    staff_referees = models.ManyToManyField(
        "soccer.Referee",
        through="TeamEventReferee",  # not translated
        blank=True,
        related_name="team_events",
        help_text="Referees running this calendar item. It appears on "
        "their schedule.",  # not translated
    )
    staff_users = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        through="TeamEventUser",  # not translated
        blank=True,
        related_name="team_events",
        help_text="Other people with an account who run this calendar item. It appears on "
        "their schedule.",  # not translated
    )
    staff = models.CharField(
        max_length=200,
        blank=True,
        help_text="An extra label for staff only, e.g. 'Jury 2'. Never shown to teams or "
        "the public.",  # not translated
    )
    #: Publish state (core.publish.state): draft while ``published_at`` is empty.
    published_at = models.DateTimeField(null=True, blank=True)
    #: What teams and the public see until the next Publish (see ``publish_snapshot``).
    published_snapshot = models.JSONField(null=True, blank=True)
    public = models.BooleanField(
        default=False,
        help_text="Also shown on the public calendar and the tournament page. The first "
        "category gives the default.",  # not translated
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.SCHEDULED)
    series = models.CharField(max_length=36, blank=True, db_index=True)
    external_ref = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    #: Set by the writer when the scheduling was chosen, so the category's default is not applied.
    scheduling_chosen = False
    #: Likewise for ``public``.
    public_chosen = False

    #: Snapshot key -> words, for the "changed since" text.
    SNAPSHOT_LABELS = {
        "name": _("name"),
        "kind": _("category"),
        "categories": _("category"),
        "start": _("start"),
        "end": _("end"),
        "tables": _("location"),
        "status": _("status"),
        "scope": _("who it is for"),
        "people": _("who it is for"),
        "audience": _("who it is for"),
        "public": _("public"),
    }

    class Meta:
        verbose_name = "calendar item"
        verbose_name_plural = "calendar items"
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
                condition=models.Q(status__in=["scheduled", "cancelled"]),
                name="core_teamevent_status_valid",
            ),
        ]

    def __init__(self, *args, **kwargs):
        # Naming ``public`` or ``scheduling`` when building a row (even as False / Normal)
        # means it was chosen: the category's default does not replace it.
        chosen_public = "public" in kwargs
        chosen_scheduling = "scheduling" in kwargs
        super().__init__(*args, **kwargs)
        if chosen_public:
            self.public_chosen = True
        if chosen_scheduling:
            self.scheduling_chosen = True
        self._loaded_kind = self.kind

    def __str__(self):
        return f"{self.name} ({self.starts_at:%-d %b %Y %H:%M %Z})"

    def save(self, *args, **kwargs):
        self.apply_default_scheduling()
        self.apply_default_public()
        self.sync_categories()
        super().save(*args, **kwargs)

    def sync_categories(self):
        """``kind`` is the first category. If code changed ``kind`` since the row was loaded the
        category list follows it; otherwise the list decides and ``kind`` follows."""
        keys = [k for k in dict.fromkeys(self.categories or []) if k]
        if not keys:
            keys = [self.kind]
        elif keys[0] != self.kind:
            if self.kind != self._loaded_kind:
                keys = [self.kind, *[k for k in keys if k != self.kind]]
            else:
                self.kind = keys[0]
        self.categories = keys
        self._loaded_kind = self.kind

    def apply_default_scheduling(self):
        """A new item whose scheduling was not chosen gets its first category's default."""
        if self._state.adding and not self.scheduling and not self.scheduling_chosen:
            keys = self.categories or [self.kind]
            row = (
                EventCategory.objects.filter(tournament_id=self.tournament_id, key=keys[0])
                .values_list("default_scheduling", flat=True)
                .first()
            )
            if row is None:
                row = KIND_PRESET_SCHEDULING.get(keys[0], "")
            self.scheduling = row

    def apply_default_public(self):
        """A new event whose Public tick was not chosen takes its first category's default."""
        if self._state.adding and not self.public and not self.public_chosen:
            keys = self.categories or [self.kind]
            default = (
                EventCategory.objects.filter(tournament_id=self.tournament_id, key=keys[0])
                .values_list("default_public", flat=True)
                .first()
            )
            self.public = bool(default)

    def get_kind_display(self) -> str:
        """The label of the first event category. Loops attach the tournament's labels once
        (``core.team_events.categories.attach_labels``); a lone event asks the database."""
        labels = getattr(self, "_category_labels", None)
        if labels is None:
            labels = dict(
                EventCategory.objects.filter(tournament_id=self.tournament_id).values_list(
                    "key", "label"
                )
            )
        return labels.get(self.kind) or self.kind.replace("_", " ").capitalize()

    @property
    def is_cancelled(self) -> bool:
        return self.status == self.Status.CANCELLED

    @property
    def is_draft(self) -> bool:
        return self.published_at is None

    @property
    def is_published(self) -> bool:
        return self.published_at is not None

    @property
    def publish_state(self) -> str:
        from core.publish import state as publish_state

        return publish_state.state(self)

    def seat_keys(self) -> list[str]:
        """``"user:<id>"`` / ``"referee:<id>"`` of the people seated on it (a role, core.people.seats),
        from the live rows (the prefetch cache when there is one)."""
        if not self.pk:
            return []
        keys = [f"user:{r.user_id}" for r in self.teameventuser_set.all() if r.role]
        return keys + [f"referee:{r.referee_id}" for r in self.teameventreferee_set.all() if r.role]

    def without_seats(self, snapshot: dict | None) -> dict | None:
        """``snapshot`` without today's seated people: seats are staff information, so taking or
        freeing one (also for someone named at the last Publish) is never a change for teams."""
        from core.people.audience import without_people
        from core.people.seats import split_key

        if not snapshot:
            return snapshot
        seated = self.seat_keys()
        if not seated:
            return snapshot
        found = [split_key(k) for k in seated]
        out = dict(snapshot)
        if out.get("audience"):
            out["audience"] = without_people(out["audience"], seated)
        if "people" in out:
            people = out["people"] or {}
            out["people"] = {
                "referees": [r for r in people.get("referees", ()) if ("referee", r) not in found],
                "users": [u for u in people.get("users", ()) if ("user", u) not in found],
            }
        return out

    def publish_snapshot(self) -> dict:
        """The working values as a snapshot: what people would see if it were published now.
        Who is seated (a person with a role, core.people.seats) is staff information: it is left out,
        so seating someone neither changes what teams were told nor marks the item changed.
        Readers of the published view lay the live seats back over it
        (``core.team_events.service.published_view``, ``core.audience.seen``)."""
        scope = {
            "disciplines": self.discipline_list,
            "leagues": sorted(lg.pk for lg in self.leagues.all()) if self.pk else [],
            "teams": sorted(t.pk for t in self.teams.all()) if self.pk else [],
        }
        return self.without_seats(
            {
                "name": self.name,
                "kind": self.kind,
                "categories": list(self.categories or [self.kind]),
                "start": self.starts_at.astimezone(datetime.UTC).isoformat(),
                "end": self.ends_at.astimezone(datetime.UTC).isoformat(),
                "tables": sorted(self.field_ids),
                "status": self.status,
                "scope": scope,
                "people": {
                    "referees": sorted(r.pk for r in self.staff_referees.all()) if self.pk else [],
                    "users": sorted(u.pk for u in self.staff_users.all()) if self.pk else [],
                },
                "audience": audience_effective(self),
                "public": self.public,
            }
        )

    def restore_snapshot(self, snapshot: dict) -> None:
        """Put the working values back to ``snapshot`` (``publish_state.discard``)."""
        from core.team_events.writes import restore_from_snapshot

        restore_from_snapshot(self, snapshot)

    @property
    def held_fields(self) -> list:
        """The tables it holds, by name (reads the prefetch cache when there is one)."""
        from core.numbering import natural_name_key

        seen = getattr(self, "_seen_fields", None)
        if seen is not None:
            return seen
        if not self.pk:
            return []
        return sorted(self.fields.all(), key=natural_name_key)

    @property
    def field_ids(self) -> frozenset:
        return frozenset(f.pk for f in self.held_fields)

    @property
    def place_label(self) -> str:
        """Where it is: the names of its locations."""
        return ", ".join(f.name for f in self.held_fields)

    # --- Scope -------------------------------------------------------------------------

    @property
    def discipline_list(self) -> list[str]:
        return [d for d in self.disciplines.split(",") if d]

    @property
    def is_avoid(self) -> bool:
        return self.scheduling == AVOID

    @property
    def is_info(self) -> bool:
        return self.scheduling == INFO

    @property
    def is_venue(self) -> bool:
        return self.kind in VENUE_KINDS

    @property
    def warns(self) -> bool:
        """Does the event warn (and does auto-place avoid it) for its teams' matches? Venue
        kinds have their own league-wide handling; "info only" never warns."""
        return not self.is_info and not self.is_venue

    @property
    def is_competition_wide(self) -> bool:
        """Everyone in the tournament is ticked (an event without an audience: nothing selected in
        its scope fields). Reads the prefetch cache when there is one."""
        if self.audience:
            return bool(self.audience.get("everyone"))
        return not (self.disciplines or self.leagues.all() or self.teams.all())

    def clean(self):
        super().clean()
        errors = {}
        known = {d.value for d in self.Discipline}
        if any(d not in known for d in self.discipline_list):
            errors["disciplines"] = _("Unknown choice of Soccer, Rescue or OnStage.")
        if self.scheduling not in SCHEDULING_VALUES:
            errors["scheduling"] = _("Unknown scheduling.")
        if self.is_avoid:
            if not self.grid_after:
                errors["grid_after"] = _("Choose where the grid continues after this block.")
        elif self.grid_after:
            errors["grid_after"] = _("Only items set to Avoid have a grid restart.")
        if self.grid_after == self.GridAfter.CUSTOM:
            if self.custom_start is None:
                errors["custom_start"] = _("Enter the time the grid restarts.")
            elif self.ends_at and self.custom_start < self.ends_at:
                errors["custom_start"] = _("The grid cannot restart before the block ends.")
        elif self.custom_start is not None:
            errors["custom_start"] = _("Only a custom restart has a start time.")
        if errors:
            raise ValidationError(errors)


class TeamEventReferee(models.Model):
    """A referee running a calendar item, with their role on it (``TeamEvent.staff_referees``).
    The table is the one the plain link used (migration ``core/0078``)."""

    teamevent = models.ForeignKey(TeamEvent, on_delete=models.CASCADE)
    referee = models.ForeignKey("soccer.Referee", on_delete=models.CASCADE)
    role = models.CharField(max_length=60, blank=True, default="")

    class Meta:
        db_table = "core_teamevent_staff_referees"
        verbose_name = "referee on a calendar item"  # not translated
        unique_together = [("teamevent", "referee")]

    def __str__(self):
        return f"{self.referee} @ {self.teamevent} ({self.role or 'staff'})"


class TeamEventUser(models.Model):
    """A person with an account running a calendar item, with their role on it
    (``TeamEvent.staff_users``). The table is the one the plain link used."""

    teamevent = models.ForeignKey(TeamEvent, on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    role = models.CharField(max_length=60, blank=True, default="")

    class Meta:
        db_table = "core_teamevent_staff_users"
        verbose_name = "person on a calendar item"  # not translated
        unique_together = [("teamevent", "user")]

    def __str__(self):
        return f"{self.user} @ {self.teamevent} ({self.role or 'staff'})"


@receiver(m2m_changed, sender=TeamEventReferee, dispatch_uid="core.seat_rows_created.referee")
@receiver(m2m_changed, sender=TeamEventUser, dispatch_uid="core.seat_rows_created.user")
@check_disable
def _log_new_seats(sender, instance, action, reverse, pk_set, **kwargs):
    """``add()`` / ``set()`` insert seat rows in bulk, past auditlog's signals: each gets its
    CREATE entry here. ``remove()`` / ``clear()`` delete row by row and are logged as deletes."""
    if action != "post_add" or not pk_set:
        return
    person = "referee_id" if sender is TeamEventReferee else "user_id"
    mine, theirs = (person, "teamevent_id") if reverse else ("teamevent_id", person)
    rows = sender.objects.filter(**{mine: instance.pk, f"{theirs}__in": pk_set})
    log_bulk(not_yet_logged(rows), action=LogEntry.Action.CREATE, changes_for=created_changes)


@receiver(m2m_changed, sender=TeamEvent.leagues.through)
def _validate_event_leagues(sender, instance, action, pk_set, reverse, **kwargs):
    if action != "pre_add" or not pk_set or reverse:
        return
    outside = League.objects.filter(pk__in=pk_set).exclude(tournament_id=instance.tournament_id)
    if outside.exists():
        names = ", ".join(sorted(lg.name for lg in outside))
        raise ValueError(
            f"Cannot scope a calendar item to leagues of another tournament: {names}"  # not translated
        )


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
    from core import audience as audience_module
    from core.models import User

    keep = set()
    directories = {}
    for event in TeamEvent.objects.filter(pk__in=pks).prefetch_related("leagues", "teams"):
        if event.disciplines:
            continue
        remaining = None
        if not (event.leagues.all() or event.teams.all()):  # its scope columns went with the rows
            if event.audience:
                if event.tournament_id not in directories:
                    directories[event.tournament_id] = audience_module.Directory(event.tournament)
                remaining = audience_module.from_values(
                    audience_module.to_values(event.audience),
                    directory=directories[event.tournament_id],
                )
                # Existing assignments survive role revocation even when the account
                # would no longer appear in the picker for a new assignment.
                remaining["people"] = list(
                    User.objects.filter(pk__in=event.audience.get("people", ())).values_list(
                        "pk", flat=True
                    )
                )
            if not remaining or not (
                remaining["everyone"]
                or remaining["disciplines"]
                or remaining["sections"]
                or remaining["people"]
            ):
                event.delete()
                continue
        if not final and (
            event.leagues.all()
            or any(
                sec.get("leagues") or (sec.get("all") and sec.get("discipline") is not None)
                for sec in (remaining or {}).get("sections", ())
            )
        ):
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
