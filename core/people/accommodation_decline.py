"""The e-mail that tells a volunteer their bed is declined: the saved text "Bed declined", which
whoever declines edits first and may leave out (``core.views.accommodation``)."""

from core.mail.language import reader_language
from core.mail.models import MailTemplate
from core.mail.volunteer_texts import compose, editable_text, send_now
from core.people.accommodation import State, decline
from core.people.approval_models import Side

PURPOSE = MailTemplate.Purpose.BED_DECLINED


def can_decline(request, side) -> bool:
    """A bed the LOC confirmed for good is the LOC's alone to decline."""
    if side != Side.LOCAL and request.state == State.CONFIRMED:
        return False
    return request.state != State.DECLINED


def declined_text(request) -> tuple[str, str, str]:
    """``(language, subject, html)`` of the saved text, to edit before it is sent."""
    return editable_text(request.person, PURPOSE)


def decline_and_tell(request, *, side, by, subject, html) -> bool:
    """Decline ``request`` and send the volunteer ``subject`` and ``html``. Returns whether the
    e-mail went out; the bed is declined either way."""
    decline(request, side=side, by=by)
    person = request.person
    return send_now(
        compose(
            person.tournament,
            PURPOSE,
            reader=person,
            subject=subject,
            html=html,
            language=reader_language(person.tournament, person),
            applicant=person,
            page="tournament:volunteer_accommodation",
        )
    )
