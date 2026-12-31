"""Visa invitation letters that the organizers send: who asked for one, and the letter they get.

A tournament where an admin turned visa letters on (``Tournament.visa_letters_offered``) asks its
volunteers whether they need one. With ``Tournament.visa_letters_by`` "The
organizers", the organizers upload a letter for each accepted volunteer who asked
(:func:`upload`): the volunteer gets the saved text "Visa letter" and downloads the letter from
their volunteer page. The e-mail carries no attachment, so the letter lies in one place only.

Only the account it was sent to and those who manage all volunteers open a letter
(``core.views.visa_letters``). Once the volunteer has another account, or none, they cannot open
it (:func:`own_letter`): the organizers upload it again. A letter is a record of the tournament:
archiving keeps it, whatever "Retain my data" says, and so does deleting the application
(:func:`kept_letters`).
"""

from collections.abc import Callable
from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Q
from django.utils.translation import gettext

from core.concurrency import snapshot_token
from core.mail.models import MailTemplate, OutboundEmail
from core.mail.volunteer_texts import address, claim, send_claimed, volunteer_mail
from core.people.models import Person
from core.people.registration import NOT_SENT, cvent_sends
from core.people.service import link_account
from core.people.visa_models import VisaLetter

MAX_FILE_MB = 10


def organizers_send(tournament) -> bool:
    """Whether ``tournament``'s organizers upload the visa letters themselves."""
    return tournament.visa_letters_offered and not cvent_sends(tournament)


def letter_of(person) -> VisaLetter | None:
    try:
        return person.visa_letter_file
    except VisaLetter.DoesNotExist:
        return None


def own_letter(person) -> VisaLetter | None:
    """The letter ``person`` can open: theirs, when it was sent to the account they have now."""
    letter = letter_of(person)
    if letter is None or letter.account_id is None or letter.account_id != person.user_id:
        return None
    return letter


def letter_token(person) -> str:
    """What a page shows of ``person``'s letter, for the stale-page check: which one they have
    (or that they have none), whether they ask for one, and where its e-mail goes."""
    letter = letter_of(person)
    return snapshot_token(
        person,
        {"letter": letter and letter.pk, "asks": person.visa_letter, "address": address(person)},
    )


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
    def opens(self) -> bool:
        """Whether the volunteer can open the letter (:func:`own_letter`)."""
        return own_letter(self.person) is not None

    @property
    def to_send(self) -> bool:
        """Whether they wait for a letter: :func:`to_send_count` counts them."""
        return self.accepted and self.person.visa_letter and not self.opens

    @property
    def address(self) -> str:
        return address(self.person)

    @property
    def mail_failed(self) -> bool:
        return self.opens and _failed(self.mail)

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


def kept_letters(tournament):
    """The letters whose application was deleted, by name: only those who manage all volunteers
    open them."""
    return VisaLetter.objects.filter(tournament=tournament, person=None).order_by("name", "pk")


def to_send_count(slug) -> int:
    """How many accepted volunteers of the tournament ``slug`` asked and have no letter yet that
    they can open (:func:`own_letter`)."""
    opened = VisaLetter.objects.filter(account=F("person__user"))
    return (
        Person.objects.filter(
            tournament__slug=slug, status=Person.Status.APPROVED, visa_letter=True
        )
        .exclude(pk__in=opened.values("person"))
        .count()
    )


def upload(person, file, then: Callable[[bool], None]) -> None:
    """Give ``person`` the letter ``file``, in place of one they had, and tell them by e-mail.
    ``then`` hears whether the e-mail went out, after the commit. The letter belongs to their
    account; without one, the account of their address is linked first. Raises ValidationError
    when they have no address, or its account is another volunteer's here."""
    if not address(person):
        raise ValidationError("Add an email address on their page first.")
    with transaction.atomic():
        Person.objects.select_for_update(no_key=True).get(pk=person.pk)
        account = link_account(person)
        VisaLetter.objects.filter(person=person).delete()
        VisaLetter.objects.create(
            tournament=person.tournament,
            person=person,
            name=person.full_name[:255],
            account=account,
            file=file,
            original_name=file.name[:255],
        )
        _send_on_commit(person, then)


def resend(person, then: Callable[[bool], None]) -> bool:
    """Send the e-mail again when the last one did not go out, under the lock :func:`upload`
    takes. False when they have no letter they can open, or its e-mail went out or is on its
    way."""
    with transaction.atomic():
        locked = Person.objects.select_for_update(no_key=True).get(pk=person.pk)
        if own_letter(locked) is None or not _failed(_last_mails([person]).get(person.pk)):
            return False
        _send_on_commit(person, then)
    return True


def _send_on_commit(person, then) -> None:
    """Save the e-mail claimed in this transaction and send it once it commits, so the send
    holds no lock (as ``core.people.registration`` does)."""
    mail = volunteer_mail(
        person.tournament,
        MailTemplate.Purpose.CVENT_REGISTERED,
        reader=person,
        applicant=person,
        tags=(MailTemplate.Purpose.VISA_LETTER,),
        news=lambda: gettext("Your visa letter is ready:"),
        letter_note=lambda: gettext(
            "Your visa invitation letter is ready. Download it from your volunteer page."
        ),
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


def remove_kept(tournament, pk) -> str | None:
    """Delete a letter of :func:`kept_letters`; returns its volunteer's name, None when there is
    no such letter."""
    letter = kept_letters(tournament).filter(pk=pk).first()
    if letter is None:
        return None
    letter.delete()
    return letter.name
