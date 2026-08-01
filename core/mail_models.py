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
``core.auth_views``'s magic-link email — see ``core.mail_views`` for the
send path. A bulk compose to N teams therefore sends N emails
synchronously in one request (acceptable at tournament team-count scale).
**Known limitation**: nothing drains ``reserved_for`` scheduled sends —
there is no background worker, so a scheduled row is created ``QUEUED``
and simply sits there until a future scheduler lands; this is documented
here rather than silently pretended to work.

Models physically live here (not ``core/models.py``) alongside their
views (``core/mail_views.py``), matching the file-layout convention the
``rescue`` app slices established (e.g. ``rescue/documents.py``,
``rescue/surveys.py``: model + views co-located, then bottom-imported
into the app's ``models.py`` purely so Django's migration autodetector
sees them — see the import block at the bottom of ``core/models.py``).
"""

from django.db import models
from django.utils import timezone


class OutboundEmail(models.Model):
    """One row per (email send, recipient) — mirrors the source's
    per-recipient ``mail`` row exactly (a bulk compose to N teams creates
    N rows, N independent sends).

    ``status`` only ever advances QUEUED -> SENT -> {OPENED, CLICKED} or
    QUEUED -> ERROR; see ``core.mail_views``'s tracking views, which never
    downgrade a CLICKED row back to OPENED/SENT, or an OPENED row back to
    SENT. ``events`` is an append-only audit trail
    (``[{"time": iso8601, "event": "queued"}, ...]``); ``click_map`` maps
    a short per-link token (NOT ``tracking_token`` — a second, per-link
    key, see ``core.mail_views.MailClickTrackingView``) to the original
    URL it stands in for.
    """

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        SENT = "sent", "Sent"
        OPENED = "opened", "Opened"
        CLICKED = "clicked", "Clicked"
        ERROR = "error", "Error"

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="outbound_emails"
    )
    team = models.ForeignKey(
        "core.Team", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    tracking_token = models.CharField(max_length=43, unique=True, db_index=True)
    to_email = models.EmailField()
    subject = models.CharField(max_length=255)
    html_body = models.TextField()
    plain_body = models.TextField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    reserved_for = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Scheduled send time; null means send now. No scheduler drains this "
        "yet — see module docstring.",
    )
    click_map = models.JSONField(default=dict, blank=True)
    events = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.subject} -> {self.to_email}"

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
        }[self.status]


class MailTemplate(models.Model):
    """DB-backed template (not flat files) so the admin-editable-at-runtime
    workflow the source's ``mail_templates.pug`` exists for is preserved.

    ``tournament=None`` marks a system/built-in template shared across
    every tournament (replaces the source's ``name.startswith('_')``
    convention); ``is_system`` rows are read-only in the UI — see
    ``core.mail_views.MailTemplateEditView`` — no delete, no in-place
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

    class Meta:
        ordering = ["-is_system", "name", "id"]

    def __str__(self):
        return self.name
