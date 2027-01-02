"""An e-mail from the tournament's mailbox becomes an enquiry, or joins the one it answers.

Everything in an inbound e-mail is untrusted. Only its text is kept (the text part, else the HTML
part turned into text), cut at ``service.MAX_BODY`` characters; attachments are dropped and
counted, so the page can say "attachment not kept". The stored text is shown as text, never as
HTML. Which enquiry it joins is decided by the signed Message-ID alone (``threads``): the subject
and the sender never decide that. No reply is sent from here.
"""

import email
import email.policy
import email.utils
from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.utils.translation import gettext_noop

from core.archive import lock_tournament
from core.enquiries import service
from core.enquiries.mailboxes import default_reader, live_readers, mailbox_of
from core.enquiries.models import Enquiry, EnquiryMessage
from core.enquiries.threads import MESSAGE_ID, answered_enquiry_pk
from core.mail.html_text import html_to_text

#: The most bytes of one e-mail that are read from the mailbox (``imap``) and parsed.
MAX_BYTES = 512 * 1024


class Unprocessable(Exception):
    """The e-mail cannot become an enquiry. Its text is a fixed sentence, safe to store and to
    show: it never quotes the e-mail."""


class NoReader(Exception):
    """No live tournament reads the mailbox any more."""


@dataclass(frozen=True)
class Parsed:
    """What is kept of one inbound e-mail."""

    from_name: str
    from_email: str
    subject: str
    text: str
    message_id: str
    references: str
    attachments: int


def _header(message, name: str) -> str:
    try:
        return str(message.get(name, "") or "")
    except ValueError, IndexError, LookupError:  # a header the parser cannot decode
        return ""


def _content(part) -> str:
    try:
        return part.get_content()
    except LookupError, ValueError, UnicodeError:  # an unknown charset or broken encoding
        payload = part.get_payload(decode=True) or b""
        return payload.decode("utf-8", errors="replace")


def parse(raw: bytes) -> Parsed | None:
    """``raw`` (one e-mail as the mailbox holds it) as a :class:`Parsed`. None when it names no
    usable sender address: there would be nobody to answer."""
    message = email.message_from_bytes(raw[:MAX_BYTES], policy=email.policy.default)
    name, address = email.utils.parseaddr(_header(message, "From"))  # not translated
    address = address.strip()
    try:
        validate_email(address)
    except ValidationError:
        return None
    plain = html = None
    attachments = 0
    for part in message.walk():
        if part.is_multipart():
            continue
        kind = part.get_content_type()
        if part.get_content_disposition() == "attachment" or not kind.startswith("text/"):
            attachments += 1
        elif kind == "text/plain" and plain is None:
            plain = _content(part)
        elif kind == "text/html" and html is None:
            html = _content(part)
        elif kind not in ("text/plain", "text/html"):
            attachments += 1
    text = plain if plain is not None and plain.strip() else html_to_text(html or "")
    message_id = _header(message, "Message-ID").strip()  # not translated
    return Parsed(
        from_name=service.clean_line(name, 200),
        from_email=address[:254],
        subject=service.clean_line(_header(message, "Subject"), 200),  # not translated
        text=service.clean_text(text) or "(The e-mail had no text.)",  # not translated: stored
        message_id=message_id if MESSAGE_ID.fullmatch(message_id) else "",
        references=f"{_header(message, 'In-Reply-To')} {_header(message, 'References')}",
        attachments=min(attachments, 999),
    )


@transaction.atomic
def receive(address: str, raw: bytes, *, uid_key: str) -> EnquiryMessage | None:
    """Store the e-mail ``raw`` that arrived in the mailbox ``address``. It joins the enquiry it
    answers (a signed Message-ID of ours, of a tournament that reads this mailbox); else it opens
    a new one: for the person who has the sender's address, or under "Something else" as an unknown sender in
    the tournament that takes those. Returns the stored message; None when it was stored before.

    Raises ``Unprocessable`` when the e-mail names no sender address (the caller sets it aside),
    and ``NoReader`` or ``TournamentArchived`` when the tournament was archived meanwhile (the
    caller leaves the e-mail unread for a later run)."""
    readers = list(live_readers(address))
    if not readers:
        raise NoReader
    parsed = parse(raw)
    if parsed is None:
        raise Unprocessable(gettext_noop("The e-mail names no sender address."))
    tournaments = [row.tournament for row in readers]
    pk = answered_enquiry_pk(parsed.references)
    if pk is not None:
        tournament_id = (
            Enquiry.objects.filter(pk=pk, tournament__in=tournaments)
            .values_list("tournament_id", flat=True)
            .first()
        )
        if tournament_id is None:
            # A signed answer may quote an entire thread. Never give it to the default reader.
            raise Unprocessable(
                gettext_noop("The original enquiry is not available in this mailbox.")
            )
    else:
        default = default_reader(readers).tournament
        ordered = [default, *(t for t in tournaments if t.pk != default.pk)]
        person = service.person_with_address(ordered, parsed.from_email)
        tournament_id = person.tournament_id if person is not None else default.pk

    tournament = lock_tournament(tournament_id)
    mailbox = mailbox_of(tournament)
    if mailbox is None or mailbox.address != address:
        raise NoReader  # the selection changed while we waited for the tournament lock

    # Check under the same lock as the insert. An IMAP key already identifies its mailbox,
    # even if a different tournament now reads it. A sender's ID is not globally trusted.
    message_id = parsed.message_id or uid_key
    stored = EnquiryMessage.objects.filter(kind=EnquiryMessage.Kind.INBOUND, message_id=message_id)
    if parsed.message_id:
        stored = stored.filter(enquiry__tournament__in=tournaments)
    if stored.exists():
        return None
    if pk is not None:
        answered = Enquiry.objects.select_for_update().get(pk=pk, tournament=tournament)
        return service.add_inbound(
            answered,
            from_email=parsed.from_email,
            body=parsed.text,
            message_id=message_id,
            attachments_dropped=parsed.attachments,
        )
    enquiry = service.open_enquiry(
        tournament,
        source=Enquiry.Source.EMAIL,
        from_name=parsed.from_name or (person.full_name if person else ""),
        from_email=parsed.from_email,
        subject=parsed.subject,
        body=parsed.text,
        person=person,
        message_id=message_id,
        attachments_dropped=parsed.attachments,
    )
    return enquiry.messages.get()
