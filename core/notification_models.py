"""Notifications (#184): per-tournament settings, the outbox and send log, the worker heartbeat.

Models live here and are bottom-imported in ``core/models.py``, like ``core.mail_models``.

``NotificationDelivery`` is both the outbox (``queued`` rows wait for ``send_after``) and the
log of what was sent to whom and why. It is not audit-registered: it is itself the record,
and the planner and sender write it constantly. Settings changes are audited.

Who runs ``manage.py send_due_notifications`` is not decided (loop container, host cron or
task queue); the models and the command do not depend on it.
"""

import datetime
import secrets

from django.conf import settings
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone

CHANNEL_EMAIL = "email"
#: ``channel`` values reserved for later (#384): only email sends today.
CHANNEL_CHOICES = [("email", "Email"), ("discord", "Discord"), ("whatsapp", "WhatsApp")]


class NotificationSettings(models.Model):
    """One tournament's notification switches. Created on the settings page's first POST."""

    tournament = models.OneToOneField(
        "core.Tournament", on_delete=models.CASCADE, related_name="notification_settings"
    )
    enabled = models.BooleanField(
        default=False,
        help_text="Master switch. Nothing is planned or sent while this is off.",
    )
    reminders_enabled = models.BooleanField(default=True, verbose_name="Send reminders")
    reminder_lead_minutes = models.PositiveSmallIntegerField(
        default=30,
        verbose_name="Reminder lead time (minutes)",
        help_text="How long before a match, run or appointment the reminder goes out (5-240).",
    )
    changes_enabled = models.BooleanField(default=True, verbose_name="Send change notices")
    batch_minutes = models.PositiveSmallIntegerField(
        default=10,
        verbose_name="Change batching window (minutes)",
        help_text=(
            "Changes are collected for this long and sent as one message; a change that is "
            "reverted inside the window sends nothing (0-60)."
        ),
    )
    quiet_start = models.TimeField(
        null=True,
        blank=True,
        default=datetime.time(22, 0),
        help_text="Change notices for later matches wait until quiet hours end (tournament time).",
    )
    quiet_end = models.TimeField(null=True, blank=True, default=datetime.time(7, 0))
    public_follow_enabled = models.BooleanField(
        default=False,
        verbose_name="Let visitors follow a team by email",
        help_text="Adds a follow form to the public team schedule; addresses are confirmed first.",
    )
    reply_to = models.EmailField(blank=True, help_text="Optional Reply-To for notification mail.")
    enabled_at = models.DateTimeField(null=True, blank=True, editable=False)
    enabled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        editable=False,
        related_name="+",
    )

    class Meta:
        verbose_name_plural = "notification settings"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(reminder_lead_minutes__gte=5, reminder_lead_minutes__lte=240),
                name="core_notificationsettings_lead_5_240",
            ),
            models.CheckConstraint(
                condition=models.Q(batch_minutes__lte=60),
                name="core_notificationsettings_batch_0_60",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(quiet_start__isnull=True, quiet_end__isnull=True)
                    | models.Q(quiet_start__isnull=False, quiet_end__isnull=False)
                ),
                name="core_notificationsettings_quiet_both_or_none",
            ),
        ]

    def __str__(self):
        return f"Notifications for tournament {self.tournament_id}"

    @classmethod
    def for_tournament(cls, tournament) -> NotificationSettings:
        """The saved row, or an unsaved default one (a GET must not create it)."""
        found = cls.objects.filter(tournament=tournament).first()
        return found if found is not None else cls(tournament=tournament)


class NotificationDelivery(models.Model):
    """One message to one address: queued, then sent or dropped. The outbox and the log."""

    class Kind(models.TextChoices):
        WELCOME = "welcome", "Welcome"
        REMINDER = "reminder", "Reminder"
        CHANGE = "change", "Change notice"
        FOLLOW_CONFIRM = "follow_confirm", "Follow confirmation"

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        SENDING = "sending", "Sending"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"
        DROPPED = "dropped", "Dropped"

    #: Kinds the runaway fuse (``NOTIFY_EMAILS_PER_HOUR``) counts. Welcome mail follows a
    #: host's recorded consent and follow confirmations have their own limit.
    FUSED_KINDS = (Kind.REMINDER, Kind.CHANGE)

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="notification_deliveries"
    )
    email = models.EmailField()
    channel = models.CharField(max_length=10, choices=CHANNEL_CHOICES, default=CHANNEL_EMAIL)
    kind = models.CharField(max_length=20, choices=Kind.choices)
    #: Teams the message is about, for scoping who may read it in the log.
    teams = models.ManyToManyField("core.Team", blank=True, related_name="notification_deliveries")
    #: True when the message is about the address's referee assignments.
    for_referee = models.BooleanField(default=False)
    #: What the message says: ``heading``, ``lines``, ``link_path``, ``manage_path`` and, for
    #: changes, the items with before and after. Rendered by ``core.notifications.render``.
    payload = models.JSONField(default=dict, blank=True)
    subject = models.CharField(max_length=255)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    reason = models.TextField(blank=True)
    send_after = models.DateTimeField(default=timezone.now)
    attempts = models.PositiveSmallIntegerField(default=0)
    dedupe_key = models.CharField(max_length=255, unique=True, null=True, blank=True)
    outbound_email = models.ForeignKey(
        "core.OutboundEmail",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="notification_deliveries",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["status", "send_after"], name="core_notifdel_status_due"),
            models.Index(fields=["tournament", "email"], name="core_notifdel_tourn_email"),
        ]

    def __str__(self):
        return f"{self.kind} to {self.email} ({self.status})"


class NotifierStatus(models.Model):
    """Singleton (pk=1): the heartbeat of the last ``send_due_notifications`` pass."""

    last_pass_at = models.DateTimeField(null=True, blank=True)
    last_pass_ms = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True)
    last_error_at = models.DateTimeField(null=True, blank=True)
    sent_last_pass = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name_plural = "notifier status"

    def __str__(self):
        return "Notifier status"

    @classmethod
    def get(cls) -> NotifierStatus:
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def age_seconds(self, now=None) -> float | None:
        if self.last_pass_at is None:
            return None
        return ((now or timezone.now()) - self.last_pass_at).total_seconds()

    def is_stale(self, now=None) -> bool:
        age = self.age_seconds(now)
        return age is None or age > settings.NOTIFIER_STALE_SECONDS


def _new_manage_token() -> str:
    return secrets.token_urlsafe(32)


class NotificationOptIn(models.Model):
    """One person's consent for one channel in one tournament.

    Keyed by address, not by contact row, so it survives a contact import that deletes and
    recreates the contacts. ``opted_out_at`` empty means active. A member contact without an
    active opt-in receives nothing, ever.
    """

    class Source(models.TextChoices):
        SELF = "self", "The person themself"
        HOST = "host", "Recorded by a host"
        CSV_IMPORT = "csv_import", "CSV import"

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="notification_optins"
    )
    email = models.EmailField()
    channel = models.CharField(max_length=10, choices=CHANNEL_CHOICES, default=CHANNEL_EMAIL)
    reminders = models.BooleanField(default=True)
    changes = models.BooleanField(default=True)
    source = models.CharField(max_length=12, choices=Source.choices)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    consent_note = models.CharField(
        max_length=200, blank=True, help_text='For example "agreed at registration".'
    )
    opted_in_at = models.DateTimeField(default=timezone.now)
    opted_out_at = models.DateTimeField(null=True, blank=True)
    manage_token = models.CharField(
        max_length=43, unique=True, default=_new_manage_token, editable=False
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                "tournament",
                Lower("email"),
                "channel",
                name="core_notificationoptin_one_per_address_channel",
            ),
            models.CheckConstraint(
                condition=models.Q(source__in=["self", "host", "csv_import"]),
                name="core_notificationoptin_source_valid",
            ),
        ]

    def __str__(self):
        return f"{self.email} ({self.channel}, {'active' if self.active else 'opted out'})"

    @property
    def active(self) -> bool:
        return self.opted_out_at is None


class NotificationRecipientState(models.Model):
    """A recipient the planner has seen. A new one is baselined silently: their current
    schedule is not reported to them as "changes". Unaudited planner bookkeeping."""

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="notification_recipients"
    )
    email = models.EmailField()
    channel = models.CharField(max_length=10, choices=CHANNEL_CHOICES, default=CHANNEL_EMAIL)
    baselined_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "email", "channel"],
                name="core_notifrecipient_unique",
            )
        ]

    def __str__(self):
        return f"{self.email} baselined {self.baselined_at:%Y-%m-%d %H:%M}"


class NotifiedItemState(models.Model):
    """What one recipient was last told about one schedule item, and what is true now.

    ``notified_fp`` is the fingerprint the person last knew (their baseline or the last
    message); ``None`` means they were told nothing yet (a newly added item). ``current_fp``
    is the latest planner reading; ``None`` means the item is gone. ``pending_since`` is set
    while the two differ: a change that is reverted before it goes out clears it, so it
    sends nothing. ``reminded_for`` is the start time a reminder already went out for.
    """

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="notified_item_states"
    )
    email = models.EmailField()
    channel = models.CharField(max_length=10, choices=CHANNEL_CHOICES, default=CHANNEL_EMAIL)
    item_key = models.CharField(max_length=80)
    notified_fp = models.JSONField(null=True, blank=True)
    current_fp = models.JSONField(null=True, blank=True)
    title = models.CharField(max_length=200, blank=True)
    pending_since = models.DateTimeField(null=True, blank=True)
    reminded_for = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "email", "channel", "item_key"],
                name="core_notifieditem_unique",
            )
        ]
        indexes = [models.Index(fields=["tournament", "email"], name="core_notifitem_tourn_email")]

    def __str__(self):
        return f"{self.email} {self.item_key}"


class TeamFollow(models.Model):
    """A visitor following a team by email, after confirming the address.

    Not audit-registered on purpose: it is a stranger's address (like ``Volunteer``), and
    its own append-only ``events`` trail says what happened. Deleted when the tournament is
    archived. Followers get public schedule data only.
    """

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="team_follows"
    )
    team = models.ForeignKey("core.Team", on_delete=models.CASCADE, related_name="follows")
    email = models.EmailField()
    token = models.CharField(max_length=43, unique=True, default=_new_manage_token, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    unsubscribed_at = models.DateTimeField(null=True, blank=True)
    events = models.JSONField(default=list, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(Lower("email"), "team", name="core_teamfollow_one_per_address")
        ]

    def __str__(self):
        return f"{self.email} follows team {self.team_id}"

    @property
    def active(self) -> bool:
        return self.confirmed_at is not None and self.unsubscribed_at is None

    def record(self, event: str) -> None:
        self.events = [*self.events, {"time": timezone.now().isoformat(), "event": event}]
