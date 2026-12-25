"""Visa invitation letters that the organizers send: who asked for one, and the letter they get.

A tournament that offers the RoboCup registration questions (``core.people.registration.offered``)
asks its volunteers whether they need a visa letter. With ``Tournament.visa_letters_by`` "The
organizers", the organizers upload a letter for each accepted volunteer who asked
(:func:`upload`): the volunteer gets the saved text "Visa letter" and downloads the letter from
their volunteer page. The e-mail carries no attachment, so the letter lies in one place only.

Only the volunteer and those who manage all volunteers open a letter
(``core.views.visa_letters``). Archiving deletes every letter (:func:`delete_letters`).
"""

from collections.abc import Callable
from dataclasses import dataclass

from django.db import transaction
from django.db.models import Q

from core.concurrency import snapshot_token
from core.mail.models import MailTemplate, OutboundEmail
from core.mail.volunteer_texts import address, claim, send_claimed, volunteer_mail
from core.people.approval_models import ApprovalMode
from core.people.models import Person
from core.people.registration import NOT_SENT
from core.people.visa_models import VisaLetter, VisaLettersBy

MAX_FILE_MB = 10


def organizers_send(tournament) -> bool:
    """Whether ``tournament``'s organizers upload the visa letters themselves."""
    return (
        tournament.approval_mode == ApprovalMode.INTERNATIONAL
        and tournament.visa_letters_by == VisaLettersBy.ORGANIZERS
    )


def letter_of(person) -> VisaLetter | None:
    try:
        return person.visa_letter_file
    except VisaLetter.DoesNotExist:
        return None


def letter_token(person) -> str:
    """What a page shows of ``person``'s letter, for the stale-page check: which one they have,
    or that they have none."""
    letter = letter_of(person)
    return snapshot_token(person, {"letter": letter and letter.pk})


def _last_mails(people) -> dict[int, OutboundEmail]:
    """The last "Visa letter" e-mail to each of ``people`` at their present address, by the
    person's pk, in one query."""
    to = {person.pk: address(person) for person in people}
    mails = OutboundEmail.objects.filter(
        person__in=to,
        kind=OutboundEmail.Kind.VOLUNTEER,
        types__has_tag=MailTemplate.Purpose.VISA_LETTER,
    ).only("person", "to_email", "status", "sent_at")
    return {
        mail.person_id: mail
        for mail in mails.order_by("created_at", "id")
        if mail.to_email == to[mail.person_id]
    }


def _failed(mail) -> bool:
    """Whether ``mail``, the last one to a volunteer with a letter, did not go out: it failed,
    was dropped, or there is none. One on its way has not failed."""
    return mail is None or mail.status in NOT_SENT


@dataclass(frozen=True)
class LetterRow:
    person: Person
    letter: VisaLetter | None
    mail: OutboundEmail | None

    @property
    def accepted(self) -> bool:
        return self.person.status == Person.Status.APPROVED

    @property
    def mail_failed(self) -> bool:
        return _failed(self.mail)

    @property
    def token(self) -> str:
        return letter_token(self.person)


def letter_rows(tournament) -> list[LetterRow]:
    """The accepted volunteers who asked for a visa letter, by name, each with their letter.
    Someone who has a letter stays when they no longer ask or are no longer accepted: it can
    still be removed."""
    people = list(
        tournament.people.filter(
            Q(status=Person.Status.APPROVED, visa_letter=True) | Q(visa_letter_file__isnull=False)
        )
        .select_related("user", "visa_letter_file")
        .order_by("last_name", "first_name", "pk")
    )
    mails = _last_mails(people)
    return [LetterRow(person, letter_of(person), mails.get(person.pk)) for person in people]


def to_send_count(slug) -> int:
    """How many accepted volunteers of the tournament ``slug`` asked and have no letter yet."""
    return Person.objects.filter(
        tournament__slug=slug,
        status=Person.Status.APPROVED,
        visa_letter=True,
        visa_letter_file__isnull=True,
    ).count()


def upload(person, file, then: Callable[[bool], None]) -> None:
    """Give ``person`` the letter ``file``, in place of one they had, and tell them by e-mail.
    ``then`` hears whether the e-mail went out, after the commit."""
    with transaction.atomic():
        Person.objects.select_for_update(no_key=True).get(pk=person.pk)
        VisaLetter.objects.filter(person=person).delete()
        VisaLetter.objects.create(person=person, file=file, original_name=file.name[:255])
        _send_on_commit(person, then)


def resend(person, then: Callable[[bool], None]) -> bool:
    """Send the e-mail again when the last one did not go out, under the lock :func:`upload`
    takes. False when there is no letter, or its e-mail went out or is on its way."""
    with transaction.atomic():
        Person.objects.select_for_update(no_key=True).get(pk=person.pk)
        has_letter = VisaLetter.objects.filter(person=person).exists()
        if not has_letter or not _failed(_last_mails([person]).get(person.pk)):
            return False
        _send_on_commit(person, then)
    return True


def _send_on_commit(person, then) -> None:
    """Save the e-mail claimed in this transaction and send it once it commits, so the send
    holds no lock (as ``core.people.registration`` does)."""
    mail = volunteer_mail(
        person.tournament, MailTemplate.Purpose.VISA_LETTER, reader=person, applicant=person
    )
    claimed = claim(mail)
    transaction.on_commit(lambda: then(claimed and send_claimed(mail)))


def remove(person) -> bool:
    """Delete ``person``'s letter. False when they have none."""
    letter = VisaLetter.objects.filter(person=person).first()
    if letter is None:
        return False
    letter.delete()
    return True


def letters_to_delete(tournament):
    """The visa letters of ``tournament``: archiving deletes them for everyone, whatever "Retain
    my data" says."""
    return VisaLetter.objects.filter(person__tournament=tournament)


def delete_letters(tournament) -> int:
    """Delete every visa letter of ``tournament`` with its stored file; returns how many there
    were. The caller holds the archiving audit context."""
    return letters_to_delete(tournament).delete()[1].get(VisaLetter._meta.label, 0)
