"""The e-mail about a changed privacy notice (issue #692): an organizer sends it, with a button
on the Settings tab, to every volunteer of the tournament who confirmed an older text. Nothing
sends it on its own. It is a volunteer mail (``core.mail.volunteer_texts``) of the saved text
``notice_changed`` and links the volunteer's page "Your data", where they confirm the new text.

Each volunteer gets it once per text: a second press queues nothing for them.
"""

import logging

from core.mail.models import OutboundEmail
from core.mail.volunteer_texts import Purpose, address, queue, volunteer_mail
from core.people.consent import confirmed_current, current_notice, language_for, notice_token
from core.people.models import Person

logger = logging.getLogger(__name__)

#: ``${my_page_url}`` of the mail.
DATA_PAGE = "tournament:volunteer_data"


def _key(person, notice) -> str:
    return f"notice-changed:{person.pk}:{notice_token(notice, language_for(person, notice))}"


def notice_mail_recipients(tournament) -> list:
    """The volunteers of ``tournament`` the mail would go to now: they confirmed another text
    than the one it shows, have an address, and were not sent the mail about this text yet.
    Empty while the tournament shows no notice."""
    notice = current_notice(tournament)
    if notice is None:
        return []
    people = [
        person
        for person in Person.objects.filter(tournament=tournament, privacy_notice__isnull=False)
        .select_related("privacy_notice", "user")
        .order_by("pk")
        if address(person) and not confirmed_current(person, notice)
    ]
    sent = set(
        OutboundEmail.objects.filter(
            dedupe_key__in=[_key(person, notice) for person in people]
        ).values_list("dedupe_key", flat=True)
    )
    return [person for person in people if _key(person, notice) not in sent]


def mail_notice_change(tournament, by) -> int:
    """Queue the mail for each of :func:`notice_mail_recipients`, as ``by`` asked with the
    button. Returns how many were queued."""
    notice = current_notice(tournament)
    queued = sum(
        queue(
            volunteer_mail(
                tournament,
                Purpose.NOTICE_CHANGED,
                to=address(person),
                applicant=person,
                page=DATA_PAGE,
                dedupe_key=_key(person, notice),
            )
        )
        for person in notice_mail_recipients(tournament)
    )
    logger.info(
        "notice_change_mail_requested",
        extra={"tournament": tournament.slug, "by": by.pk, "queued": queued},
    )
    return queued
