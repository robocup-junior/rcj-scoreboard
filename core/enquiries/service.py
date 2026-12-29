"""Opening an enquiry, adding to it, answering it. Callers hold the tournament's lock
(``core.archive.lock_tournament``), so an archived tournament takes none of this. The exceptions
run without it: ``deliver_reply`` (it talks to the e-mail server) and ``record_sent_reply``
(called from the mail views, ``deliver_reply`` and the outbox drain), and an archive may delete
the enquiry meanwhile."""

from urllib.parse import urlencode

from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.html import escape, linebreaks
from django.utils.translation import gettext

from core.enquiries.mailboxes import mailbox_of
from core.enquiries.models import Enquiry, EnquiryMessage
from core.enquiries.questions import may_be_named
from core.enquiries.threads import MESSAGE_ID, new_message_id
from core.mail.language import language_of_address
from core.mail.models import OutboundEmail
from core.mail.views import send_outbound_email
from core.mail.volunteer_texts import full_url
from core.people.applications import held_sports
from core.people.models import Person

#: The longest message kept, in characters. A longer one is cut, and says so.
MAX_BODY = 20_000
CUT_NOTE = "\n\n[The message was longer. The rest was not kept.]"  # not translated: stored


def contact_url(slug: str = "", step: str = "") -> str:
    """The contact page with the tournament ``slug`` chosen, about the checklist step ``step``."""
    query = {key: value for key, value in (("tournament", slug), ("step", step)) if value}
    return reverse("core:contact") + (f"?{urlencode(query)}" if query else "")


def clean_text(text: str, limit: int = MAX_BODY) -> str:
    """``text`` as an enquiry keeps it: no NUL bytes, Unix line ends, at most ``limit``
    characters."""
    text = (text or "").replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(text) > limit:
        text = text[:limit].rstrip() + CUT_NOTE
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


def subject_about(about: str) -> str:
    """The subject of a question about a checklist step; empty takes the message's start."""
    return f"Question about: {about}" if about else ""  # not translated: stored


def league_of(person: Person | None, category: str) -> dict:
    """``category`` and ``sport`` of a question by ``person``. One about "Something else" is filed
    under their league when the roles they hold are all in one; staff can change that. It does
    not choose who reads it (``core.enquiries.access``)."""
    sports = (
        held_sports(person) if person is not None and category == Enquiry.Category.GENERAL else ()
    )
    if len(sports) != 1:
        return {"category": category, "sport": ""}
    return {"category": Enquiry.Category.LEAGUE, "sport": next(iter(sports))}


def filed(tournament, asker, email: str, category: str) -> dict:
    """``person``, ``category`` and ``sport`` of a contact page question to ``tournament``, asked
    there or handed over later. An address proves nothing, so it files under no league."""
    if asker is None:
        person = person_with_address([tournament], email)
        return {"person": person, "category": category, "sport": ""}
    person = tournament.people.filter(user=asker).first()
    return {"person": person, **league_of(person, category)}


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
    """A new enquiry with its first message; ``tournament`` None is a question for the site
    admins. ``person`` is who asked, when we know them;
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


def add_reply(enquiry, author, body: str) -> EnquiryMessage:
    """A reply that was already sent. The caller saves ``enquiry``."""
    return _add(enquiry, EnquiryMessage.Kind.REPLY, body, author=author)


def add_note(enquiry, author, body: str) -> EnquiryMessage:
    """A note only the staff read. It is not sent, and the enquiry waits as before."""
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


def _knows_tournament(enquiry) -> bool:
    """Whether a reply may name the tournament: the asker wrote to its mailbox, or it is public,
    or they see it or have a volunteer record there (``questions.may_be_named``)."""
    return (
        enquiry.source == Enquiry.Source.EMAIL
        or enquiry.tournament.is_public
        or enquiry.person_id is not None
        or (enquiry.asker is not None and bool(may_be_named(enquiry.asker, [enquiry])))
    )


def _footer(enquiry, reply_to: str, *, named: bool) -> str:
    """The line under a reply, in the asker's language."""
    tournament = enquiry.tournament
    with translation.override(language_of_address(tournament, enquiry.from_email)):
        if not named:
            return gettext(
                "Please do not answer this e-mail. To write to us again, use %(link)s"
            ) % {"link": full_url(contact_url())}
        if reply_to:
            return gettext(
                "You can answer this e-mail. Your answer reaches the same people at %(tournament)s."
            ) % {"tournament": tournament.name}
        return gettext(
            "Please do not answer this e-mail. To write to %(tournament)s again, use %(link)s"
        ) % {"tournament": tournament.name, "link": full_url(contact_url(tournament.slug))}


def queue_reply(enquiry, author, body: str, *, resolve: bool = False) -> EnquiryMessage:
    """Keep ``body`` on ``enquiry`` as a reply and its e-mail as a row of Outgoing messages,
    claimed as ``sending`` so the outbox leaves it to ``deliver_reply``. Should the process die
    before that, the outbox takes the row up after its claim expires and sends it itself.

    An answer to that e-mail goes to the tournament's mailbox (Reply-To) and joins the enquiry
    by the reply's signed Message-ID. The row keeps those headers, so it carries them whenever
    it is sent. An asker who may not know the tournament gets neither its name nor its mailbox."""
    tournament = enquiry.tournament
    body = clean_text(body)
    named = _knows_tournament(enquiry)
    mailbox = mailbox_of(tournament) if named else None
    reply_to = mailbox.address if mailbox else ""
    message_id = new_message_id(enquiry, reply_to)
    footer = _footer(enquiry, reply_to, named=named)
    headers = {"Message-ID": message_id}  # not translated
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
        subject=f"Re: {enquiry.subject}"[:255],  # not translated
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
