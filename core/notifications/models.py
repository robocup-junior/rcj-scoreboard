"""Notifications (#184): per-tournament settings, the outbox and send log, the worker heartbeat.

Models live here and are bottom-imported in ``core/models/__init__.py``, like ``core.mail.models``.

The outbox and the log of what was sent to whom and why are ``core.OutboundEmail`` rows
(``core.mail.models``): ``queued`` notification rows wait for ``send_after``. That model is
not audit-registered: it is itself the record, and the planner and sender write it
constantly. Settings changes are audited.

The stack's ``scheduler`` service runs ``manage.py send_due_notifications`` every minute
(``scripts/run-scheduler.sh``); the models and the command do not depend on who calls it.
"""

import datetime
import secrets

from django.conf import settings
from django.db import models
from django.db.models.functions import Coalesce, Lower
from django.utils import timezone
from django.utils.translation import gettext, gettext_noop
from django.utils.translation import gettext_lazy as _

CHANNEL_EMAIL = "email"
#: ``channel`` values reserved for later (#384): only email sends today.
CHANNEL_CHOICES = [
    ("email", _("Email")),
    ("discord", "Discord"),  # not translated
    ("whatsapp", "WhatsApp"),  # not translated
]
#: Why a pass stopped early, as ``NotifierStatus.last_error`` keeps it (``passes.PassResult``).
STOPS = (
    gettext_noop("Stopped: sending is switched off"),
    gettext_noop("Stopped: no PUBLIC_BASE_URL"),
    gettext_noop("Stopped: hourly fuse"),
)


class NotificationSettings(models.Model):
    """One tournament's notification switches. Created on the settings page's first POST."""

    tournament = models.OneToOneField(
        "core.Tournament", on_delete=models.CASCADE, related_name="notification_settings"
    )
    enabled = models.BooleanField(
        default=False,
        help_text=_("Master switch. Nothing is planned or sent while this is off."),
    )
    reminders_enabled = models.BooleanField(default=True, verbose_name=_("Send reminders"))
    changes_enabled = models.BooleanField(default=True, verbose_name=_("Send change notices"))
    batch_minutes = models.PositiveSmallIntegerField(
        default=3,
        verbose_name=_("Change batching window (minutes)"),
        help_text=_(
            "Changes are collected for this long and sent as one message; a change that is "
            "reverted inside the window sends nothing (0-60)."
        ),
    )
    email_unactivated_referees = models.BooleanField(
        default=False,
        verbose_name=_("Also email referees who haven't activated their account yet"),
        help_text=_(
            "Active referees with a sign-in email but no account yet get the schedule emails "
            "too, after one welcome message with an opt-out link. Disabled referees and "
            "referees whose request was declined are never emailed. Off by default."
        ),
    )
    public_follow_enabled = models.BooleanField(
        default=False,
        verbose_name=_("Let visitors follow a team by email"),
        help_text=_(
            "Adds a follow form to the public team schedule; addresses are confirmed first."
        ),
    )
    reply_to = models.EmailField(
        blank=True, help_text=_("Optional Reply-To for notification message.")
    )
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
                condition=models.Q(batch_minutes__lte=60),
                name="core_notificationsettings_batch_0_60",
            ),
        ]

    def __str__(self):
        return f"Notifications for tournament {self.tournament_id}"  # not translated

    def save(self, *args, **kwargs):
        creating = self._state.adding
        super().save(*args, **kwargs)
        if creating:
            from core.notifications import reminders

            reminders.seed(self.tournament)

    @classmethod
    def for_tournament(cls, tournament) -> NotificationSettings:
        """The saved row, or an unsaved default one (a GET must not create it)."""
        found = cls.objects.filter(tournament=tournament).first()
        return found if found is not None else cls(tournament=tournament)


class ReminderRule(models.Model):
    """What reminds whom, how long before (C2 section 1.2). One table for every level.

    The selectors say where the rule applies; which are set is its *level*: nothing set is
    the tournament, ``discipline``, ``league``, ``team`` (a team implies its league) or
    ``item_key`` (one calendar item). ``category=""`` is a wildcard at any level. The most
    specific rule that matches an item wins (``core.notifications.reminders.resolve``); ``minimum`` is
    what the levels below may not drop.

    ``reminders`` is a list of ``{"before": minutes}`` or ``{"at": ISO time}``.
    """

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="reminder_rules"
    )
    category = models.CharField(max_length=40, blank=True)
    discipline = models.CharField(max_length=16, blank=True)
    league = models.ForeignKey(
        "core.League", null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    team = models.ForeignKey(
        "core.Team", null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    item_key = models.CharField(max_length=80, blank=True)
    reminders = models.JSONField(default=list, blank=True)
    minimum = models.JSONField(default=list, blank=True)
    set_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        editable=False,
        related_name="+",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            # One rule per set of selectors; the empty ones count as equal (NULL does not).
            models.UniqueConstraint(
                "tournament",
                "category",
                "discipline",
                Coalesce("league", 0),
                Coalesce("team", 0),
                "item_key",
                name="core_reminderrule_unique_selectors",
            )
        ]

    def __str__(self):
        what = self.category or "everything"
        return f"Reminders for {what} (tournament {self.tournament_id})"  # not translated


#: The scheduler runs the timed work every 5 minutes; three missed rounds mean its loop stalled.
TIMED_WORK_STALE = datetime.timedelta(minutes=15)


def base_url_missing_in_production() -> bool:
    """Links in messages need ``PUBLIC_BASE_URL``; test mode sends nothing, so it may be unset."""
    return not settings.PUBLIC_BASE_URL and not settings.MAIL_TEST_MODE


class NotifierStatus(models.Model):
    """Singleton (pk=1): the heartbeat of the last ``send_due_notifications`` pass, and when the
    scheduler itself last ran each of its two commands. "Run now" on the Sending messages page
    moves ``last_pass_at`` (and so hides the late warning) but not the scheduler's stamps."""

    last_pass_at = models.DateTimeField(null=True, blank=True)
    #: The pass at ``last_pass_at`` came from "Run now", not the scheduler.
    last_pass_manual = models.BooleanField(default=False)
    #: The scheduler's last ``send_due_notifications`` pass.
    scheduler_pass_at = models.DateTimeField(null=True, blank=True)
    #: The scheduler's last ``generate_regular_notifications`` run (the timed volunteer work).
    timed_work_at = models.DateTimeField(null=True, blank=True)
    last_pass_ms = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True)
    last_error_at = models.DateTimeField(null=True, blank=True)
    sent_last_pass = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name_plural = "notifier status"

    def __str__(self):
        return "Notifier status"  # not translated

    @classmethod
    def get(cls) -> NotifierStatus:
        obj, _created = cls.objects.get_or_create(pk=1)
        return obj

    @classmethod
    def current(cls) -> NotifierStatus | None:
        """The row if it exists; unlike ``get`` it never writes, so a GET page can use it."""
        return cls.objects.filter(pk=1).first()

    def age_seconds(self, now=None) -> float | None:
        if self.last_pass_at is None:
            return None
        return ((now or timezone.now()) - self.last_pass_at).total_seconds()

    def is_stale(self, now=None) -> bool:
        age = self.age_seconds(now)
        return age is None or age > settings.NOTIFIER_STALE_SECONDS

    def health_problem(self, now=None) -> str:
        """Why the scheduler is unhealthy (``send_due_notifications --check``), or "". Only the
        scheduler's own runs count, so a "Run now" never makes a stopped scheduler look fine."""
        now = now or timezone.now()
        stale = datetime.timedelta(seconds=settings.NOTIFIER_STALE_SECONDS)
        if self.scheduler_pass_at is None or now - self.scheduler_pass_at > stale:
            return "No recent scheduler pass of send_due_notifications."  # not translated
        if self.timed_work_at is None or now - self.timed_work_at > TIMED_WORK_STALE:
            return "No recent scheduler run of generate_regular_notifications."  # not translated
        if self.planning_failed(self.scheduler_pass_at):
            return f"The last pass failed: {self.last_error}"  # not translated
        if base_url_missing_in_production():
            return "PUBLIC_BASE_URL is not set, so nothing is sent."
        return ""

    def planning_failed(self, at) -> bool:
        """The pass at ``at`` hit a planner error (not a normal "Stopped: ..." early stop)."""
        return (
            self.last_error_at is not None
            and self.last_error_at == at
            and not self.last_error.startswith("Stopped:")  # not translated
        )

    def current_problem(self) -> str:
        """``last_error`` while it belongs to the latest pass, else "": a clean pass resolves it.
        Why the pass stopped is in the reader's language, an error as it was."""
        if self.last_error_at is not None and self.last_error_at == self.last_pass_at:
            return gettext(self.last_error)
        return ""


def _new_manage_token() -> str:
    return secrets.token_urlsafe(32)


class NotificationOptIn(models.Model):
    """One person's consent for one channel in one tournament.

    Keyed by address, not by contact row, so it survives a contact import that deletes and
    recreates the contacts. ``opted_out_at`` empty means active. A member contact without an
    active opt-in receives nothing, ever.
    """

    class Source(models.TextChoices):
        SELF = "self", _("The person themself")
        HOST = "host", _("Recorded by an organizer")
        CSV_IMPORT = "csv_import", _("CSV import")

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
        max_length=200, blank=True, help_text=_('For example "agreed at registration".')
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
        return f"{self.email} baselined {self.baselined_at:%-d %b %Y %H:%M %Z}"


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
    # With several reminders per item: ``{"start": ISO, "sent": [point keys]}`` (S16).
    reminded_points = models.JSONField(default=dict, blank=True)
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

    Not audit-registered on purpose: it is a stranger's address (like ``Person``), and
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
