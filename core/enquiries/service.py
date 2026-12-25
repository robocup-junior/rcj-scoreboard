"""Opening an enquiry, adding to it, answering it. Callers hold the tournament's lock
(``core.archive.lock_tournament``), so an archived tournament takes none of this. The exceptions
run without it: ``deliver_reply`` (it talks to the e-mail server) and ``record_sent_reply``
(called from the mail views, ``deliver_reply`` and the outbox drain), and an archive may delete
the enquiry meanwhile."""

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.html import escape, linebreaks

from core.activity.audit import audit_context
from core.calendar.hours import day_label
from core.enquiries import access
from core.enquiries.mailboxes import mailbox_of
from core.enquiries.models import Enquiry, EnquiryMessage
from core.enquiries.threads import MESSAGE_ID, new_message_id
from core.mail.models import OutboundEmail
from core.mail.sending import send_outbound_email
from core.mail.volunteer_texts import page_url
from core.models.hours import tournament_tz
from core.people import response_times
from core.people.models import Person

#: The longest message kept, in characters. A longer one is cut, and says so.
MAX_BODY = 20_000
CUT_NOTE = "\n\n[The message was longer. The rest was not kept.]"
OVERDUE_REASON = "The reply was overdue."


def clean_text(text: str) -> str:
    """``text`` as an enquiry keeps it: no NUL bytes, Unix line ends, at most ``MAX_BODY``
    characters."""
    text = (text or "").replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(text) > MAX_BODY:
        text = text[:MAX_BODY].rstrip() + CUT_NOTE
    return text


def clean_line(text: str, limit: int) -> str:
    """One line of at most ``limit`` characters: a subject or a name."""
    return " ".join((text or "").replace("\x00", "").split())[:limit]


def person_with_address(tournaments, email: str) -> Person | None:
    """The person of one of ``tournaments`` (best first) who has the address ``email``, by their
    own record or their account. None for an address nobody has."""
    if not email:
        return None
    for tournament in tournaments:
        person = (
            Person.objects.filter(tournament=tournament)
            .filter(Q(email__iexact=email) | Q(user__email__iexact=email))
            .order_by("pk")
            .first()
        )
        if person is not None:
            return person
    return None


def _add(enquiry, kind, body, **fields) -> EnquiryMessage:
    message = EnquiryMessage.objects.create(enquiry=enquiry, kind=kind, body=body, **fields)
    enquiry.last_message_at = message.created_at
    return message


def open_enquiry(
    tournament,
    *,
    source: str,
    from_email: str,
    body: str,
    from_name: str = "",
    subject: str = "",
    category: str = Enquiry.Category.GENERAL,
    sport: str = "",
    step: str = "",
    person: Person | None = None,
    asker=None,
    message_id: str = "",
    attachments_dropped: int = 0,
) -> Enquiry:
    """A new enquiry with its first message. ``person`` is who asked, when we know them;
    ``asker`` the account of a volunteer who asked signed in."""
    body = clean_text(body)
    subject = clean_line(subject, 200) or clean_line(body, 80) or "(no subject)"
    enquiry = Enquiry.objects.create(
        tournament=tournament,
        person=person,
        asker=asker,
        source=source,
        from_name=clean_line(from_name, 200),
        from_email=from_email,
        unknown_sender=person is None and asker is None,
        category=category,
        sport=sport if category == Enquiry.Category.LEAGUE else "",
        step=step,
        subject=subject,
    )
    _add(
        enquiry,
        EnquiryMessage.Kind.INBOUND,
        body,
        from_email=from_email,
        message_id=message_id,
        attachments_dropped=attachments_dropped,
    )
    return enquiry


def add_inbound(
    enquiry, *, from_email: str, body: str, message_id: str = "", attachments_dropped: int = 0
) -> EnquiryMessage:
    """The asker wrote again: the message joins ``enquiry``, which waits for the staff again and
    is open again when it was resolved or closed."""
    message = _add(
        enquiry,
        EnquiryMessage.Kind.INBOUND,
        clean_text(body),
        from_email=from_email,
        message_id=message_id,
        attachments_dropped=attachments_dropped,
    )
    enquiry.awaits_staff = True
    if enquiry.is_done:
        enquiry.status = Enquiry.Status.OPEN
    enquiry.save(update_fields=["awaits_staff", "status", "last_message_at"])
    return message


def add_note(enquiry, author, body: str) -> EnquiryMessage:
    """A note only the staff read. It is not sent, and the enquiry still waits."""
    return EnquiryMessage.objects.create(
        enquiry=enquiry, kind=EnquiryMessage.Kind.NOTE, author=author, body=clean_text(body)
    )


def _answered_message_id(enquiry) -> str:
    """The Message-ID of the asker's last e-mail, so their mail program shows our reply below
    it. Empty when they never wrote by e-mail, or their ID is not one we would send back."""
    last = (
        enquiry.messages.filter(kind=EnquiryMessage.Kind.INBOUND)
        .exclude(message_id="")
        .order_by("-created_at", "-id")
        .values_list("message_id", flat=True)
        .first()
    )
    return last if last and MESSAGE_ID.fullmatch(last) else ""


def queue_reply(enquiry, author, body: str, *, resolve: bool = False) -> EnquiryMessage:
    """Keep ``body`` on ``enquiry`` as a reply and its e-mail as a row of Outgoing messages,
    claimed as ``sending`` so the outbox leaves it to ``deliver_reply``. Should the process die
    before that, the outbox takes the row up after its claim expires and sends it itself.

    An answer to that e-mail goes to the tournament's mailbox (Reply-To) and joins the enquiry
    by the reply's signed Message-ID. The row keeps those headers, so it carries them whenever
    it is sent."""
    tournament = enquiry.tournament
    body = clean_text(body)
    mailbox = mailbox_of(tournament)
    reply_to = mailbox.address if mailbox else ""
    message_id = new_message_id(enquiry, reply_to)
    if reply_to:
        footer = (
            f"You can answer this e-mail. Your answer reaches the same people at {tournament.name}."
        )
    else:
        footer = (
            f"Please do not answer this e-mail. To write to {tournament.name} again, use "
            f"{page_url(tournament, 'tournament:contact')}"
        )
    headers = {"Message-ID": message_id}
    if reply_to:
        headers["Reply-To"] = reply_to
    if answered := _answered_message_id(enquiry):
        headers["In-Reply-To"] = answered
        headers["References"] = answered
    row = OutboundEmail(
        tournament=tournament,
        to_email=enquiry.from_email,
        types=[OutboundEmail.Kind.ENQUIRY],
        sport=enquiry.sport,
        send_after=timezone.now(),
        subject=f"Re: {enquiry.subject}"[:255],
        html_body=f"{linebreaks(escape(body))}<p>{escape(footer)}</p>",
        plain_body=f"{body}\n\n{footer}\n",
        status=OutboundEmail.Status.SENDING,
        claimed_at=timezone.now(),
        attempts=1,
        payload={"headers": headers, "resolve": resolve},
    )
    row.save()
    row.record_event("queued")
    message = _add(
        enquiry,
        EnquiryMessage.Kind.REPLY,
        body,
        author=author,
        message_id=message_id,
        outbound=row,
    )
    enquiry.save(update_fields=["last_message_at"])
    return message


def deliver_reply(message: EnquiryMessage) -> bool:
    """Send outside the tournament lock. The common sender also handles outbox retries."""
    row = message.outbound
    send_outbound_email(row)
    return row.status == OutboundEmail.Status.SENT


@transaction.atomic
def record_sent_reply(row: OutboundEmail) -> None:
    """Commit delivery and the state change together, whether sent now or by the outbox."""
    # Archive deletes enquiries before their mail. Lock in that order after SMTP returns.
    message = (
        EnquiryMessage.objects.filter(outbound=row, kind=EnquiryMessage.Kind.REPLY)
        .only("enquiry_id")
        .first()
    )
    enquiry = None
    if message is not None:
        enquiry = Enquiry.objects.select_for_update().filter(pk=message.enquiry_id).first()
    row.sent_at = timezone.now()
    if not OutboundEmail.objects.filter(pk=row.pk).update(sent_at=row.sent_at):
        # The archive deleted the mail during delivery. Don't recreate it.
        row.status = OutboundEmail.Status.SENT
        return
    row.record_event("sent", status=OutboundEmail.Status.SENT)
    if enquiry is None:
        return
    # Messages are inserted under the tournament lock. IDs order even simultaneous messages.
    newer = enquiry.messages.filter(pk__gt=message.pk)
    if newer.filter(
        Q(kind=EnquiryMessage.Kind.INBOUND)
        | Q(kind=EnquiryMessage.Kind.REPLY, outbound__sent_at__isnull=False)
    ).exists():
        return
    enquiry.awaits_staff = False
    if row.payload.get("resolve") and not enquiry.is_done:
        enquiry.status = Enquiry.Status.RESOLVED
    elif enquiry.status == Enquiry.Status.OPEN:
        enquiry.status = Enquiry.Status.IN_PROGRESS
    enquiry.save(update_fields=["awaits_staff", "status"])


def release_overdue_assignments(tournament, now) -> int:
    """The timed job (``generate_regular_notifications``): set each assigned enquiry whose reply
    was due before ``now`` (the tournament's response time for enquiries,
    ``core.people.response_times``) back to Nobody, so everyone who sees it knows they may answer.
    A staff note on the thread and the change log both give the reason. One assigned after it went
    overdue keeps its assignee, who took it on knowing. Returns how many were freed."""
    tz = tournament_tz(tournament)
    assigned = access.with_waiting_since(
        access.awaiting_reply(Enquiry.objects.filter(tournament=tournament, assignee__isnull=False))
    ).select_related("assignee")
    released = 0
    for enquiry in assigned:
        due = response_times.due(tournament, "enquiries", enquiry.waiting_since, tz)
        if due is None or due > now:
            continue
        if due <= enquiry.waiting_since:
            # Due the moment the asker wrote (a tournament day, or a date already past): Overdue
            # shows it, but freeing it would take every enquiry from its assignee at each follow-up.
            continue
        if enquiry.assigned_at is None or enquiry.assigned_at >= due:
            continue
        with transaction.atomic():
            # A reply sent since the list was read no longer waits: ``deliver_reply`` takes only
            # the enquiry's row lock, not the tournament's.
            locked = Enquiry.objects.select_for_update().filter(pk=enquiry.pk)
            if not access.awaiting_reply(locked).values_list("pk", flat=True):
                continue
            holder = enquiry.assignee
            enquiry.unassigned_from, enquiry.assignee = holder, None
            with audit_context(additional_data={"reason": OVERDUE_REASON}):
                enquiry.save(update_fields=["assignee", "unassigned_from"])
            local = due.astimezone(tz)
            add_note(
                enquiry,
                None,
                f"No longer assigned to {holder.get_full_name() or holder.email}: the reply was "
                f"due {day_label(local)}, {local:%H:%M %Z}. Anyone who sees this "
                "enquiry may answer it.",
            )
        released += 1
    return released
