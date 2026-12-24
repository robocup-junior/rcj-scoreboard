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
from django.utils import timezone

from core.mail.models import MailTemplate
from core.mail.volunteer_texts import claim, send_claimed, volunteer_mail
from core.people.approval_models import ApprovalMode
from core.people.models import Person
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


@dataclass(frozen=True)
class LetterRow:
    person: Person
    letter: VisaLetter | None

    @property
    def accepted(self) -> bool:
        return self.person.status == Person.Status.APPROVED


def letter_rows(tournament) -> list[LetterRow]:
    """The accepted volunteers who asked for a visa letter, by name, each with their letter.
    Someone who has a letter stays when they no longer ask or are no longer accepted: it can
    still be removed."""
    people = (
        tournament.people.filter(
            Q(status=Person.Status.APPROVED, visa_letter=True) | Q(visa_letter_file__isnull=False)
        )
        .select_related("user", "visa_letter_file")
        .order_by("last_name", "first_name", "pk")
    )
    return [LetterRow(person, letter_of(person)) for person in people]


def to_send_count(slug) -> int:
    """How many accepted volunteers of the tournament ``slug`` asked and have no letter yet."""
    return Person.objects.filter(
        tournament__slug=slug,
        status=Person.Status.APPROVED,
        visa_letter=True,
        visa_letter_file__isnull=True,
    ).count()


def upload(person, file, by, then: Callable[[bool], None]) -> None:
    """Give ``person`` the letter ``file``, in place of one they had, and tell them by e-mail.
    ``then`` hears whether the e-mail went out, after the commit."""
    with transaction.atomic():
        Person.objects.select_for_update(no_key=True).get(pk=person.pk)
        # One by one: each deletion removes its stored file.
        for old in VisaLetter.objects.filter(person=person):
            old.delete()
        letter = VisaLetter.objects.create(
            person=person, file=file, original_name=file.name[:255], size=file.size, uploaded_by=by
        )
        _send_on_commit(letter, then)


def resend(person, then: Callable[[bool], None]) -> bool:
    """Send the e-mail again when the last one did not go out. False when there is no letter or
    its e-mail went out."""
    with transaction.atomic():
        letter = VisaLetter.objects.select_for_update().filter(person=person).first()
        if letter is None or letter.sent_at:
            return False
        _send_on_commit(letter, then)
    return True


def _send_on_commit(letter, then) -> None:
    """Save the e-mail claimed in this transaction and send it once it commits, so the send
    holds no lock (as ``core.people.registration`` does)."""
    person = letter.person
    mail = volunteer_mail(
        person.tournament, MailTemplate.Purpose.VISA_LETTER, reader=person, applicant=person
    )
    claimed = claim(mail)

    def send():
        went = claimed and send_claimed(mail)
        if went:
            letter.sent_at = timezone.now()
            letter.save(update_fields=["sent_at"])
        then(went)

    transaction.on_commit(send)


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
