"""Mail: admin compose/send to teams, delivery/sent log, template manager,
click/open tracking.

Source (CMS migration plan, Phase 4/5 §E "Mail"): a per-recipient ``mail``
row (bulk send to N teams = N rows), a Bull/Redis queue with a global
1-msg/sec rate limit, href-rewrite click tracking + a 1x1-pixel open
tracker, and a flat-file admin-editable template pool (10 files, 6
system-triggered/undeletable, 4 pure compose-time picks).

Scoreboard has no async task runner (no Celery/RQ/django-q in
``pyproject.toml``); the plan's binding decision ("Mail queue: synchronous
send now") is to send inline in the request, exactly like
``core.auth_views``'s magic-link email — see ``core.mail.views`` for the
send path. A bulk compose to N teams therefore sends N emails
synchronously in one request, bounded per SMTP operation by
``EMAIL_TIMEOUT`` and per request by ``MAIL_BATCH_SECONDS``. There is no
scheduled ("send later") sending: without a background worker nothing
could drain it.

Models physically live here (not ``core/models/``) alongside their
view modules (``core/mail/views.py``, ``compose_views.py``,
``template_views.py``), matching the file-layout convention the
``rescue`` app slices established (model + views co-located, then bottom-imported
into the app's ``models.py`` purely so Django's migration autodetector
sees them — see the import block at the bottom of ``core/models/__init__.py``).
"""

import secrets

from django.db import models
from django.db.models import Lookup
from django.utils import timezone

from core.notifications.models import CHANNEL_CHOICES, CHANNEL_EMAIL


class TagListField(models.TextField):
    """A list of short tags, stored as ``|reminder|change|`` so that "has this tag" is one
    ``LIKE`` that works on every database (``has_tag``). Tags are lowercase words."""

    description = "A list of tags"

    def from_db_value(self, value, expression, connection):
        return self.to_python(value)

    def to_python(self, value):
        if isinstance(value, list):
            return value
        return [t for t in (value or "").split("|") if t]

    def get_prep_value(self, value):
        tags = self.to_python(value) if not isinstance(value, list) else value
        for tag in tags:
            if not tag or "|" in tag or any(c in tag for c in "%\\"):
                raise ValueError(f"{tag!r} is not a tag")
        return f"|{'|'.join(tags)}|" if tags else ""

    def get_default(self):
        return []


@TagListField.register_lookup
class HasTag(Lookup):
    """``types__has_tag="change"``: the list holds that tag."""

    lookup_name = "has_tag"

    def as_sql(self, compiler, connection):
        lhs, lhs_params = self.process_lhs(compiler, connection)
        rhs, rhs_params = self.process_rhs(compiler, connection)
        return f"{lhs} LIKE {rhs} ESCAPE '\\'", [*lhs_params, *rhs_params]

    def get_prep_lookup(self):
        escaped = str(self.rhs).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return f"%|{escaped}|%"


def new_tracking_token() -> str:
    return secrets.token_urlsafe(32)


#: The reason of a row that test mode "sent" without delivering it (``MAIL_TEST_MODE``).
TEST_MODE_REASON = "would have been sent (test mode)"


class OutboundEmail(models.Model):
    """One row per (email send, recipient) — mirrors the source's
    per-recipient ``mail`` row exactly (a bulk compose to N teams creates
    N rows, N independent sends).

    ``status`` only ever advances QUEUED -> SENT -> {OPENED, CLICKED} or
    QUEUED -> ERROR; see ``core.mail.views``'s tracking views, which never
    downgrade a CLICKED row back to OPENED/SENT, or an OPENED row back to
    SENT. ``events`` is an append-only audit trail
    (``[{"time": iso8601, "event": "queued"}, ...]``); ``click_map`` maps
    a short per-link token (NOT ``tracking_token`` — a second, per-link
    key, see ``core.mail.views.MailClickTrackingView``) to the original
    URL it stands in for.

    The same row is the notification outbox and log (``kind`` other than ``compose``): a
    notification is queued with its ``payload`` and no body, rendered at send time, retried
    with ``attempts`` and ``send_after``, and ends ``sent``, ``error`` or ``dropped``. The
    notification columns are NULL or empty on composed mail. ``core.notifications.outbox``
    drains it.

    ``sport`` and ``team_name`` are copies taken when the mail is created, so the sent log
    keeps scoping and naming the mail after its team is deleted.
    """

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        SENT = "sent", "Sent"
        OPENED = "opened", "Opened"
        CLICKED = "clicked", "Clicked"
        ERROR = "error", "Error"
        SENDING = "sending", "Sending"
        DROPPED = "dropped", "Dropped"

    class Kind(models.TextChoices):
        COMPOSE = "compose", "Composed by an organizer"
        ENQUIRY = "enquiry", "Answer to an enquiry"
        WELCOME = "welcome", "Welcome"
        REMINDER = "reminder", "Reminder"
        CHANGE = "change", "Change notice"
        FOLLOW_CONFIRM = "follow_confirm", "Follow confirmation"
        HANDIN_REMINDER = "handin_reminder", "Document reminder"
        REVIEW_DIGEST = "review_digest", "Review digest"
        ARCHIVE_PROMPT = "archive_prompt", "Archive reminder"
        VOLUNTEER = "volunteer", "Volunteer application"

    #: Kinds the notifier queues and sends. Composed and volunteer mail are not here, so the
    #: schedule notification switches do not gate them. The reviewer digest and the host archive
    #: prompt follow roles, outside schedule opt-ins.
    NOTIFICATION_KINDS = (
        Kind.WELCOME,
        Kind.REMINDER,
        Kind.CHANGE,
        Kind.FOLLOW_CONFIRM,
        Kind.REVIEW_DIGEST,
        Kind.ARCHIVE_PROMPT,
    )
    #: Kinds the runaway fuse (``NOTIFY_EMAILS_PER_HOUR``) counts. Welcome mail follows a
    #: host's recorded consent and follow confirmations have their own limit.
    FUSED_KINDS = (Kind.REMINDER, Kind.CHANGE)

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="outbound_emails"
    )
    #: The send this row belongs to (composed mail); empty on planner mail (reminders, changes).
    mailing = models.ForeignKey(
        "core.Mailing", on_delete=models.SET_NULL, null=True, blank=True, related_name="emails"
    )
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.COMPOSE)
    #: Mail types, as tags: a reminder that also tells about a change is both. ``kind`` stays
    #: the first one while the code moves over; filters match any.
    types = TagListField(blank=True)
    team = models.ForeignKey(
        "core.Team", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    #: The volunteer a volunteer mail went to (``volunteer_texts.compose``), so archiving finds
    #: it after the volunteer changed address (#692). Empty on other mail and on mail older
    #: than the field that no single volunteer's address matched (migration 0016).
    person = models.ForeignKey(
        "core.Person", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    #: Copies taken at send time (``stamp_from_teams``), kept when the team is deleted.
    #: ``sport`` is a ``League.Type`` value, empty when unknown or when a notification
    #: covers teams of several sports.
    sport = models.CharField(max_length=16, blank=True, db_index=True)
    team_name = models.CharField(max_length=200, blank=True)
    tracking_token = models.CharField(
        max_length=43, unique=True, db_index=True, default=new_tracking_token
    )
    to_email = models.EmailField()
    subject = models.CharField(max_length=255)
    html_body = models.TextField(blank=True)
    plain_body = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    click_map = models.JSONField(default=dict, blank=True)
    events = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    # Notification columns: empty on composed mail.
    channel = models.CharField(max_length=10, choices=CHANNEL_CHOICES, default=CHANNEL_EMAIL)
    #: Teams a notification is about, for scoping who may read it in the log.
    teams = models.ManyToManyField("core.Team", blank=True, related_name="notification_mails")
    #: True when the message is about the address's referee assignments.
    for_referee = models.BooleanField(default=False)
    #: What the message says: ``heading``, ``lines``, ``link_path``, ``manage_path`` and, for
    #: changes, the items with before and after. Rendered by ``core.notifications.render``.
    #: On a reply to an enquiry: ``headers``, the message headers every send of the row carries
    #: (its signed Message-ID, so an answer finds the enquiry whoever sends the row).
    payload = models.JSONField(default=dict, blank=True)
    #: Why a notification waits, was dropped or failed, in words for the log.
    reason = models.TextField(blank=True)
    send_after = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    #: The calendar item a reminder is about: its category (``match``, ``shift``) and key
    #: (``soccer.match:12:7``). Empty on mail that is not about one item (composed mail, a
    #: welcome, a change notice that lists several).
    item_kind = models.CharField(max_length=40, blank=True)
    item_key = models.CharField(max_length=255, blank=True)
    dedupe_key = models.CharField(max_length=255, unique=True, null=True, blank=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["status", "send_after"], name="core_outmail_status_due"),
            models.Index(fields=["tournament", "to_email"], name="core_outmail_tourn_email"),
        ]

    def __str__(self):
        return f"{self.subject} -> {self.to_email}"

    def save(self, *args, **kwargs):
        if self._state.adding:
            self.stamp_from_team()
        if not self.types:
            self.types = [self.kind]
        elif self.types[0] in self.Kind.values:
            self.kind = self.types[0]
        super().save(*args, **kwargs)

    @staticmethod
    def sport_and_name(teams, *, for_referee: bool = False) -> tuple[str, str]:
        """``(sport, team_name)`` to store for mail about ``teams``: the sport when they all
        share one, the name when there is exactly one team. Referee mail is soccer."""
        teams = list(teams)
        sports = {t.league.league_type for t in teams if t.league_id}
        if for_referee and not sports:
            sports = {"soccer"}
        sport = sports.pop() if len(sports) == 1 else ""
        return sport, (teams[0].name if len(teams) == 1 else "")

    def stamp_from_team(self) -> None:
        """Copy the sport and name of ``team`` onto the row (if not set already)."""
        if self.team_id is None:
            return
        team = self.team
        if not self.sport and team.league_id:
            self.sport = team.league.league_type
        if not self.team_name:
            self.team_name = team.name

    @property
    def team_label(self) -> str:
        """The team's name now, else the name stored when the mail was sent."""
        return self.team.name if self.team_id else self.team_name

    @property
    def sports_label(self) -> str:
        """The sport(s) the mail is about: its own sport, else those a notification records in
        ``recipient_sports`` (a mail to teams of several sports has no single ``sport``)."""
        from core.models import League

        sports = {self.sport} if self.sport else set(self.payload.get("recipient_sports") or {})
        return ", ".join(label for value, label in League.Type.ordered_choices() if value in sports)

    def record_event(self, event: str, *, status: str | None = None) -> None:
        """Append a timestamped event and, if given and forward-moving,
        advance ``status``. Callers control "forward-moving" (e.g. the
        open/click tracking views refuse to downgrade CLICKED/OPENED) —
        this just performs the write."""
        self.events = [*self.events, {"time": timezone.now().isoformat(), "event": event}]
        update_fields = ["events"]
        if status is not None and status != self.status:
            self.status = status
            update_fields.append("status")
        self.save(update_fields=update_fields)

    @property
    def pill_class(self) -> str:
        """CSS ``.pill.<class>`` modifier (see rcj-theme.css) for the
        sent-log table's status column."""
        return {
            self.Status.QUEUED: "mute",
            self.Status.SENT: "ok",
            self.Status.OPENED: "accent",
            self.Status.CLICKED: "accent",
            self.Status.ERROR: "danger",
            self.Status.SENDING: "mute",
            self.Status.DROPPED: "mute",
        }[self.status]


class Mailing(models.Model):
    """One composed send: its text, who gets it, and its state.

    ``draft``: kept but not queued (Mail -> Drafts, or "Don't send" on a scheduled one).
    ``scheduled``: goes out at ``send_at``; it has no ``OutboundEmail`` rows yet, the outbox
    pass expands it then (``core.notifications.outbox.expand_due_mailings``). ``sending`` and
    ``sent``: the rows exist, ``OutboundEmail.mailing`` groups them.

    The recipients are either ``fixed`` (frozen when queued: ``fixed_recipients`` is a list of
    ``{"email", "team_id"}``) or a rule, ``recipient_rule``, evaluated at ``send_at`` by
    ``core.mail.recipients.evaluate`` so the list is the live one at that moment.
    """

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SCHEDULED = "scheduled", "Scheduled"
        SENDING = "sending", "Sending"
        SENT = "sent", "Sent"

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="mailings"
    )
    subject = models.CharField(max_length=255)
    html_body = models.TextField(blank=True)
    plain_body = models.TextField(blank=True)
    #: The subject and HTML in the tournament's other languages (core.i18n.content).
    translations = models.JSONField(default=dict, db_default={}, blank=True)
    template = models.ForeignKey(
        "core.MailTemplate", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    purpose = models.CharField(max_length=40, blank=True)
    recipient_rule = models.JSONField(default=dict, blank=True)
    fixed = models.BooleanField(default=False)
    fixed_recipients = models.JSONField(default=list, blank=True)
    send_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    created_by = models.ForeignKey(
        "core.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["status", "send_at"], name="core_mailing_status_due")]

    def __str__(self):
        return f"{self.subject} ({self.status})"

    @property
    def who(self) -> str:
        """Who gets it, in words: the frozen list, or the rule that is checked when it goes."""
        if self.fixed:
            count = len(self.fixed_recipients or [])
            return f"{count} recipient{'s' if count != 1 else ''} (fixed)"
        if (self.recipient_rule or {}).get("audience") is not None:
            from core.mail.recipients import describe

            return (
                f"{describe(self.recipient_rule, self.tournament)} (checked again when it is sent)"
            )
        return "everyone who matches (checked again when it is sent)"

    def hold(self, *, actor=None) -> bool:
        """ "Don't send": a scheduled Mailing becomes a draft. It has no rows yet, so nothing
        else is removed. Returns False (and changes nothing) when it was not scheduled."""
        from django.db import transaction

        with transaction.atomic():
            # The conditional update is the lock: an expansion that claimed it first wins.
            if not Mailing.objects.filter(pk=self.pk, status=self.Status.SCHEDULED).update(
                status=self.Status.DRAFT, updated_at=timezone.now()
            ):
                self.refresh_from_db(fields=["status"])
                return False
            from core.activity.audit import log_change, updated_changes

            changes = updated_changes(self, status=self.Status.DRAFT)
            self.status = self.Status.DRAFT
            log_change(self, action=1, actor=actor, changes=changes)
        return True


class MailTemplate(models.Model):
    """DB-backed template (not flat files) so the admin-editable-at-runtime
    workflow the source's ``mail_templates.pug`` exists for is preserved.

    ``tournament=None`` marks a system/built-in template shared across
    every tournament (replaces the source's ``name.startswith('_')``
    convention); ``is_system`` rows are read-only in the UI — see
    ``core.mail.template_views.MailTemplateEditView`` — no delete, no in-place
    edit, no per-tournament fork. Simpler than forking, and a host who
    wants a variant can always create a new tournament-scoped template
    seeded from the system one via the compose picker.
    """

    tournament = models.ForeignKey(
        "core.Tournament",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="mail_templates",
    )
    name = models.CharField(max_length=120)
    subject = models.CharField(max_length=255)
    html_body = models.TextField()
    is_system = models.BooleanField(default=False)

    class Purpose(models.TextChoices):
        HANDIN_REMINDER = "handin_reminder", "Document reminder"
        APPLICATION_RECEIVED = "application_received", "Application received"
        INFO_NEEDED = "info_needed", "More information needed"
        WITHDRAWN = "withdrawn", "Withdrawn"
        CVENT_INVITED = "cvent_invited", "Register in Cvent"
        REGISTRATION_REMINDER = "registration_reminder", "Registration reminder"
        ACCOMMODATION_FORM = "accommodation_form", "Confirm accommodation"
        ACCOMMODATION_REMINDER = "accommodation_reminder", "Accommodation reminder"
        ACCEPTED = "accepted", "Accepted"
        ROLE_ASSIGNED = "role_assigned", "Your role"
        REJECTED = "rejected", "Not accepted"
        WAITLISTED = "waitlisted", "Waiting list"
        PENDING_APPROVALS = "pending_approvals", "Applications waiting"
        NEW_COMMENT = "new_comment", "New note"
        DRAFT_REMINDER = "draft_reminder", "Finish your application"
        NOTICE_CHANGED = "notice_changed", "Privacy notice changed"
        CVENT_REGISTERED = "cvent_registered", "Registered, and visa letter"
        ACCOMMODATION_CONFIRMED = "accommodation_confirmed", "Accommodation confirmed"
        BED_WAITLISTED = "bed_waitlisted", "No bed"
        VISA_LETTER = "visa_letter", "Visa letter"
        CHECKIN_TOMORROW = "checkin_tomorrow", "Check-in tomorrow"
        CHECKIN_MISSING = "checkin_missing", "Not checked in yet"
        #: Written by hand on Email volunteers (core.views.volunteer_message): no saved text.
        VOLUNTEER_MESSAGE = "volunteer_message", "Email to volunteers"

    class Topic(models.TextChoices):
        """What a template is for: the headings of the template list and the pickers. An email
        to teams and one to volunteers fill in different values, so a template is for one."""

        TEAMS = "teams", "Teams and leagues"
        APPLICATIONS = "applications", "Volunteers: applications"
        REGISTRATION = "registration", "Volunteers: registration and visa letters"
        ACCOMMODATION = "accommodation", "Volunteers: accommodation"
        ONSITE = "onsite", "Volunteers: check-in and on site"
        VOLUNTEERS = "volunteers", "Volunteers: other"

    #: A *saved text* (glossary): the tournament's text for one purpose, which every send of
    #: that purpose opens in the editor prefilled. Blank for an ordinary template.
    purpose = models.CharField(max_length=24, blank=True, default="", choices=Purpose.choices)
    #: What an ordinary template is for; a saved text's follows from its purpose
    #: (``core.mail.template_access.topic_of``).
    topic = models.CharField(
        "purpose", max_length=16, choices=Topic.choices, default=Topic.TEAMS, db_default="teams"
    )
    #: The group whose template it is: a sport's committee, or ``loc``. Blank: the organizers',
    #: which everyone who writes emails may use.
    owner = models.CharField(max_length=16, blank=True, default="", db_default="")
    #: The text in the tournament's other languages (core.i18n.content).
    translations = models.JSONField(default=dict, db_default={}, blank=True)
    #: Who saved it ("Save as template…" on the compose screen); blank for seeded rows.
    created_by = models.ForeignKey(
        "core.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        verbose_name = "message template"
        verbose_name_plural = "message templates"
        ordering = ["-is_system", "name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "purpose"],
                condition=~models.Q(purpose=""),
                name="mailtemplate_one_text_per_purpose",
            )
        ]

    def __str__(self):
        return self.name
