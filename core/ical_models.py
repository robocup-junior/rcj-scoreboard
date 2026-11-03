"""iCal models (#411): export links here; import feeds are added by the feed steps.

Imported by ``core.models`` (bottom import), which also registers them for the audit log.
"""

import secrets

from django.conf import settings
from django.db import models

#: ``secrets.token_urlsafe(32)`` is 43 characters.
TOKEN_LENGTH = 43


def new_token() -> str:
    return secrets.token_urlsafe(32)


class CalendarExportLink(models.Model):
    """A private, revocable URL that serves an iCal feed (``/ical/<token>.ics``).

    The token is a bearer secret: it is never written to the audit log (``exclude_fields``),
    never put in a mail, and rotating it invalidates the old URL at once. Exactly the target
    matching ``scope`` is set (a ``CheckConstraint``).
    """

    class Scope(models.TextChoices):
        EVENT = "event", "Whole event (staff)"
        LEAGUE = "league", "League"
        TEAM = "team", "Team"
        REFEREE = "referee", "Referee"

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="calendar_export_links"
    )
    scope = models.CharField(max_length=10, choices=Scope.choices)
    league = models.ForeignKey(
        "core.League", null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    team = models.ForeignKey(
        "core.Team", null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    referee = models.ForeignKey(
        "soccer.Referee", null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    token = models.CharField(
        max_length=TOKEN_LENGTH, unique=True, default=new_token, editable=False
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    rotated_at = models.DateTimeField(null=True, blank=True)
    # Bumped at most once an hour (``core.ical.views``), so a poll is not a write.
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["scope", "id"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(
                        scope="event", league__isnull=True, team__isnull=True, referee__isnull=True
                    )
                    | models.Q(
                        scope="league",
                        league__isnull=False,
                        team__isnull=True,
                        referee__isnull=True,
                    )
                    | models.Q(
                        scope="team", team__isnull=False, league__isnull=True, referee__isnull=True
                    )
                    | models.Q(
                        scope="referee",
                        referee__isnull=False,
                        league__isnull=True,
                        team__isnull=True,
                    )
                ),
                name="core_calendarexportlink_one_target",
            ),
            # One ACTIVE link per target; a revoked one stays as history.
            models.UniqueConstraint(
                fields=["tournament"],
                condition=models.Q(scope="event", revoked_at__isnull=True),
                name="core_calendarexportlink_one_event",
            ),
            models.UniqueConstraint(
                fields=["league"],
                condition=models.Q(scope="league", revoked_at__isnull=True),
                name="core_calendarexportlink_one_league",
            ),
            models.UniqueConstraint(
                fields=["team"],
                condition=models.Q(scope="team", revoked_at__isnull=True),
                name="core_calendarexportlink_one_team",
            ),
            models.UniqueConstraint(
                fields=["referee"],
                condition=models.Q(scope="referee", revoked_at__isnull=True),
                name="core_calendarexportlink_one_referee",
            ),
        ]

    def __str__(self):
        return f"{self.get_scope_display()} calendar link ({self.pk})"

    @property
    def active(self) -> bool:
        return self.revoked_at is None

    @property
    def target(self):
        return {"event": self.tournament, "league": self.league, "team": self.team}.get(
            self.scope
        ) or (self.referee if self.scope == "referee" else None)


class CalendarFeed(models.Model):
    """An iCal address a tournament subscribes to (#411). The ``url`` is a SECRET (a calendar's
    "secret address" works as a password): it is excluded from the audit log, never shown to
    anyone but hosts (masked even to them), never in an error message or a template."""

    class Kind(models.TextChoices):
        BLOCKED = "blocked", "Blocked (nothing is placed)"
        SOFT = "soft", "Soft (avoided, may be used with a warning)"
        INFO = "info", "Info (shown, no effect)"
        HIDDEN = "hidden", "Hidden (counted, not shown)"

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="calendar_feeds"
    )
    name = models.CharField(max_length=100)
    url = models.TextField(help_text="https address of the iCal feed. Treated as a secret.")
    default_kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.INFO)
    leagues = models.ManyToManyField(
        "core.League",
        blank=True,
        related_name="calendar_feeds",
        help_text="Leave empty for every league.",
    )
    show_public = models.BooleanField(
        default=False,
        help_text="Let imported info entries show on team and public schedules. Off: staff only.",
    )
    enabled = models.BooleanField(default=True)
    interval_minutes = models.PositiveSmallIntegerField(default=60)
    # Sync state (excluded from the audit log, so a sync does not flood it).
    etag = models.CharField(max_length=200, blank=True)
    last_modified = models.CharField(max_length=100, blank=True)
    content_hash = models.CharField(max_length=64, blank=True)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    last_ok_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=300, blank=True)
    consecutive_failures = models.PositiveSmallIntegerField(default=0)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    #: Audit exclusions: the secret and the machine-written sync state.
    AUDIT_EXCLUDED = (
        "url",
        "etag",
        "last_modified",
        "content_hash",
        "last_attempt_at",
        "last_ok_at",
        "last_error",
        "consecutive_failures",
    )

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(default_kind__in=["blocked", "soft", "info", "hidden"]),
                name="core_calendarfeed_kind_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(interval_minutes__gte=15), name="core_calendarfeed_interval_min"
            ),
        ]

    def __str__(self):
        return self.name

    def clean(self):
        from django.core.exceptions import ValidationError

        from core.ical.fetch import FeedFetchError, normalise_url, validate_url

        super().clean()
        if self.url:
            self.url = normalise_url(self.url)
            try:
                validate_url(self.url)
            except FeedFetchError as exc:
                raise ValidationError({"url": str(exc)}) from None

    @property
    def masked_url(self) -> str:
        from core.ical.fetch import mask_url

        return mask_url(self.url)


class CalendarFeedRule(models.Model):
    """First matching rule wins: "category contains Meal" gives soft."""

    class Field(models.TextChoices):
        SUMMARY = "summary", "Title"
        CATEGORY = "category", "Category"
        LOCATION = "location", "Location"

    feed = models.ForeignKey(CalendarFeed, on_delete=models.CASCADE, related_name="rules")
    order = models.PositiveSmallIntegerField(default=0)
    field = models.CharField(max_length=10, choices=Field.choices)
    contains = models.CharField(max_length=100, help_text="Case-insensitive part of the text.")
    kind = models.CharField(max_length=10, choices=CalendarFeed.Kind.choices)

    class Meta:
        ordering = ["feed", "order", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(kind__in=["blocked", "soft", "info", "hidden"]),
                name="core_calendarfeedrule_kind_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(field__in=["summary", "category", "location"]),
                name="core_calendarfeedrule_field_valid",
            ),
        ]

    def __str__(self):
        return f"{self.get_field_display()} contains {self.contains!r}: {self.kind}"


class ImportedEvent(models.Model):
    """One occurrence a feed produced: the staging layer between the feed and the event blocks.
    Derived data, rebuilt by every sync, so not audited (each sync logs a summary instead)."""

    feed = models.ForeignKey(CalendarFeed, on_delete=models.CASCADE, related_name="events")
    uid = models.CharField(max_length=255)
    recurrence_key = models.CharField(max_length=40, blank=True)
    summary = models.CharField(max_length=200, blank=True)
    location = models.CharField(max_length=200, blank=True)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    all_day = models.BooleanField(default=False)
    categories = models.CharField(max_length=300, blank=True)
    source_hash = models.CharField(max_length=40)
    # A host's per-event choice; survives syncs.
    kind_override = models.CharField(
        max_length=10, choices=CalendarFeed.Kind.choices, blank=True, default=""
    )
    kind = models.CharField(max_length=10, choices=CalendarFeed.Kind.choices)
    # A host's per-event public / not-public choice for the blocks this event makes. ``None``
    # follows the feed's setting. Survives syncs, like ``kind_override``.
    public_override = models.BooleanField(null=True, blank=True, default=None)
    last_seen_at = models.DateTimeField()

    class Meta:
        ordering = ["starts_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["feed", "uid", "recurrence_key"], name="core_importedevent_occurrence_uniq"
            ),
        ]
        indexes = [models.Index(fields=["feed", "starts_at"], name="core_importedevent_feed_start")]

    def __str__(self):
        return self.summary or self.uid


class CalendarSyncRun(models.Model):
    """One sync attempt. Kept for the last 30 runs per feed (the sync prunes)."""

    class Status(models.TextChoices):
        OK = "ok", "Synced"
        UNCHANGED = "unchanged", "Unchanged"
        ERROR = "error", "Failed"
        HELD = "held", "Held for review"

    class Trigger(models.TextChoices):
        MANUAL = "manual", "Sync now"
        SCHEDULED = "scheduled", "Scheduled"
        COMMAND = "command", "Command"

    feed = models.ForeignKey(CalendarFeed, on_delete=models.CASCADE, related_name="runs")
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)
    trigger = models.CharField(max_length=10, choices=Trigger.choices)
    status = models.CharField(max_length=10, choices=Status.choices)
    added = models.PositiveIntegerField(default=0)
    updated = models.PositiveIntegerField(default=0)
    removed = models.PositiveIntegerField(default=0)
    unchanged = models.PositiveIntegerField(default=0)
    hidden = models.PositiveIntegerField(default=0)
    outside_dates = models.PositiveIntegerField(default=0)
    flagged = models.PositiveIntegerField(default=0)
    error = models.CharField(max_length=300, blank=True)
    # ``[{"match_code", "teams", "when", "block", "problem"}]``, at most 200.
    clashes = models.JSONField(default=list, blank=True)
    # What a held sync would do, for the "Apply anyway" page: ``{"remove": n, "total": n}``.
    held_detail = models.JSONField(default=dict, blank=True)
    # The fetched calendar a held sync was planned from (parsed occurrences only, never the URL),
    # so "Apply anyway" applies exactly what the host saw while it is fresh. Cleared on apply.
    held_plan = models.JSONField(default=dict, blank=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-started_at", "-id"]

    def __str__(self):
        return f"{self.feed_id} {self.started_at:%Y-%m-%d %H:%M} {self.status}"


class HandDeletedBlock(models.Model):
    """An imported block a person deleted by hand (#411). While this row exists the sync does not
    bring that block back; the feed page lists these ("Hidden by hand") with a restore button.
    Goes with its imported event when the calendar drops the event."""

    feed = models.ForeignKey(CalendarFeed, on_delete=models.CASCADE, related_name="hand_deleted")
    source_event = models.ForeignKey(
        ImportedEvent, on_delete=models.CASCADE, related_name="hand_deleted"
    )
    date = models.DateField()
    league = models.ForeignKey(
        "core.League", null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    name = models.CharField(max_length=100)
    starts_at = models.TimeField()
    ends_at = models.TimeField()
    kind = models.CharField(max_length=10)
    deleted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    deleted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date", "starts_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["source_event", "date", "league"],
                condition=models.Q(league__isnull=False),
                name="core_handdeletedblock_event_day_league_uniq",
            ),
            models.UniqueConstraint(
                fields=["source_event", "date"],
                condition=models.Q(league__isnull=True),
                name="core_handdeletedblock_event_day_uniq",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.date})"
