"""The records of an enquiry: the enquiry, its messages and the tournament's mailbox."""

from django.conf import settings
from django.db import models
from django.utils.translation import gettext, pgettext, pgettext_lazy
from django.utils.translation import gettext_lazy as _

from core.mail.reasons import shown_reason
from core.roles import SPORTS_ORDERED

SPORT_CHOICES = [(sport.value, sport.label) for sport in SPORTS_ORDERED]


class Enquiry(models.Model):
    """One question to a tournament, with its status and who looks after it. Without a
    tournament it is a general question from the contact page, which the site admins answer or
    hand to a tournament (``core.enquiries.site``)."""

    class Source(models.TextChoices):
        QUESTION = "question", _("Volunteer question")
        FORM = "form", _("Contact form")
        EMAIL = "email", _("E-mail")

    class Category(models.TextChoices):
        LEAGUE = "league", _("A league")
        ACCOMMODATION = "accommodation", _("Accommodation")
        REGISTRATION = "registration", _("Registration")
        VISA = "visa", _("Visa letter")
        GENERAL = "general", _("Something else")

    class Status(models.TextChoices):
        OPEN = "open", pgettext_lazy("question", "Open")
        IN_PROGRESS = "in_progress", pgettext_lazy("question", "In progress")
        RESOLVED = "resolved", pgettext_lazy("question", "Resolved")
        CLOSED = "closed", pgettext_lazy("question", "Closed")

    tournament = models.ForeignKey(
        "core.Tournament",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="enquiries",
    )
    #: The volunteer who asked, or whose address the sender used. Empty: nobody we know.
    person = models.ForeignKey(
        "core.Person", on_delete=models.CASCADE, null=True, blank=True, related_name="enquiries"
    )
    #: The account that asked a volunteer question, so they find it again on their page.
    asker = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    source = models.CharField(max_length=8, choices=Source.choices)
    from_name = models.CharField(max_length=200, blank=True)
    from_email = models.EmailField()
    #: Nobody of the tournament has the sender's address.
    unknown_sender = models.BooleanField(default=False)
    category = models.CharField(max_length=13, choices=Category.choices, default=Category.GENERAL)
    #: The league (a sport) of a league enquiry. Empty: none named.
    sport = models.CharField(max_length=16, choices=SPORT_CHOICES, blank=True)
    #: The checklist step a volunteer asked about (``core.people.checklist``). Empty: none.
    step = models.CharField(max_length=40, blank=True)
    subject = models.CharField(max_length=200)
    status = models.CharField(max_length=11, choices=Status.choices, default=Status.OPEN)
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    #: When the assignee was last set; a reply overdue since before it frees the enquiry
    #: (``core.enquiries.overdue``).
    assigned_at = models.DateTimeField(null=True, blank=True)
    #: Who held it until the reply went overdue and the timed job unassigned them.
    unassigned_from = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    #: The asker wrote last: the staff have not answered yet.
    awaits_staff = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_message_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = "enquiries"
        ordering = ["-last_message_at", "-id"]
        indexes = [models.Index(fields=["tournament", "status"])]

    def __str__(self) -> str:
        """The label in the audit log. The contact page asks for no subject, so there
        ``subject`` is the start of the message, which the log never keeps."""
        if self.source == self.Source.EMAIL:
            return self.subject
        return f"Enquiry {self.pk} from the contact page"  # not translated: the audit log

    @property
    def is_done(self) -> bool:
        return self.status in (self.Status.RESOLVED, self.Status.CLOSED)

    @property
    def category_label(self) -> str:
        """The category, with the league of a league enquiry ("League: Soccer")."""
        if self.category == self.Category.LEAGUE and self.sport:
            return gettext("League: %(sport)s") % {"sport": self.get_sport_display()}
        return self.get_category_display()

    @property
    def source_words(self) -> str:
        """Where it came from, within a line of text."""
        return {
            self.Source.QUESTION: pgettext("within a line", "volunteer question"),
            self.Source.FORM: pgettext("within a line", "contact form"),
            self.Source.EMAIL: pgettext("within a line", "e-mail"),
        }[self.source]


class EnquiryMessage(models.Model):
    """One message of an enquiry: from the asker, a reply sent to them, or a staff note."""

    class Kind(models.TextChoices):
        INBOUND = "in", _("From the asker")
        REPLY = "out", _("Reply")
        NOTE = "note", _("Staff note")

    enquiry = models.ForeignKey(Enquiry, on_delete=models.CASCADE, related_name="messages")
    kind = models.CharField(max_length=4, choices=Kind.choices)
    #: The staff member who wrote a reply or a note.
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    #: The address an inbound message came from.
    from_email = models.EmailField(blank=True)
    #: Plain text, always: what came by e-mail is never kept as HTML.
    body = models.TextField()
    #: An inbound Message-ID or, if missing, a local IMAP UID key. A reply's own ID is signed.
    message_id = models.CharField(max_length=255, blank=True, db_index=True)
    #: How many attachments of an inbound e-mail were not kept.
    attachments_dropped = models.PositiveSmallIntegerField(default=0)
    #: The sent-log row of a reply.
    outbound = models.ForeignKey(
        "core.OutboundEmail", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} of enquiry {self.enquiry_id}"

    @property
    def by_email(self) -> bool:
        """An inbound message that came through the mailbox, not a form."""
        return self.kind == self.Kind.INBOUND and bool(self.message_id)


class EnquiryMailbox(models.Model):
    """The mailbox a tournament reads for enquiries. It names one of the deployment's mailboxes
    by address: how to sign in to it is in the deployment's settings, never here. Tournaments
    that name the same address share that mailbox."""

    tournament = models.OneToOneField(
        "core.Tournament", on_delete=models.CASCADE, related_name="enquiry_mailbox"
    )
    address = models.EmailField(_("Mailbox"), blank=True)
    takes_unknown_senders = models.BooleanField(
        _("E-mail from unknown senders opens an enquiry here"),
        default=True,
        help_text=_(
            "When several tournaments read the same mailbox, an e-mail from someone none of"
            " them knows goes to the one that ticks this."
        ),
    )
    #: The last run of ``fetch_enquiry_mail``: when, how many e-mails it stored, what failed.
    last_checked_at = models.DateTimeField(null=True, blank=True)
    last_fetched = models.PositiveIntegerField(default=0)
    last_error = models.CharField(max_length=300, blank=True)
    #: E-mails the command could not process. They stay in the mailbox, unread and flagged, and
    #: later runs skip them: how many the last run that reached the mailbox counted, and why the
    #: latest one was set aside (a fixed sentence, never a word of the e-mail).
    set_aside = models.PositiveIntegerField(default=0)
    set_aside_reason = models.CharField(max_length=300, blank=True)

    def __str__(self) -> str:
        return self.address or "No mailbox"  # not translated

    @property
    def last_error_text(self) -> str:
        return shown_reason(self.last_error)

    @property
    def set_aside_text(self) -> str:
        return shown_reason(self.set_aside_reason)
