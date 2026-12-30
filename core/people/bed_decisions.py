"""What a confirmer decides beside one bed at a time (``core.people.accommodation``): several beds
at once (:func:`confirm_many`), the form back to the volunteer (:func:`send_back`, :func:`reopen`),
and no bed, where the request goes on the waiting list for a bed or gets none at all.

About no bed the confirmer writes to the volunteer first: the email starts as the tournament's saved
text "No bed" with the reason in it (:func:`draft`), and goes out as they changed it, or not at
all (:func:`give_none`).
"""

from functools import partial

from django.utils import translation
from django.utils.html import escape
from django.utils.translation import gettext as _

from core.mail.volunteer_texts import compose, editable_text, queue, send_now
from core.people.accommodation import (
    BED_PAGE,
    NeedsConfirm,
    Purpose,
    Refused,
    State,
    bed_mail,
    confirm,
    day_words,
    deadline_passed,
    decide,
    needs_look,
)

#: What a request without a bed becomes, by the ``?as=`` of the page.
WAITING_LIST, NONE = State.WAITLISTED, State.DECLINED


def confirm_many(requests, *, by, ledger) -> tuple[list[str], list[str]]:
    """Confirm each of ``requests`` (of ``ledger``) as asked and queue its email. Returns the names
    confirmed, and a sentence for each one that needs a look: not to confirm, not registered,
    without the way of travelling or the proof it needs, or over the beds, which only a confirmer's yes on the request's own
    page allows."""
    done, left = [], []
    for request in requests:
        name = request.person.full_name
        if request.state != State.ASKED:
            left.append(f"{name} has no answer that waits to be confirmed.")
            continue
        if why := needs_look(request):
            left.append(f"{name} {why}.")
            continue
        try:
            queued = confirm(request, by=by, ledger=ledger, deliver=queue)
        except NeedsConfirm as exc:
            left.append(f"{name}'s bed goes over the beds: {exc.text}.")
        except Refused as exc:
            left.append(str(exc))
        else:
            ledger.take(request)
            done.append(name)
            if not queued:
                left.append(f"{name} has no email address, so no email goes out.")
    return done, left


def _new_day(request, due_on) -> None:
    if due_on is None and deadline_passed(request):
        raise Refused("Their day to answer by is over: choose a new one.")
    request.due_on = due_on or request.due_on


def send_back(request, *, by, note, due_on=None) -> bool:
    """Send ``request`` back to the volunteer with ``note``, by mail too, to answer by ``due_on``
    when their day is over (else :class:`Refused`); their next answer is to confirm again. Returns
    whether the e-mail went out."""
    _new_day(request, due_on)
    decide(request, State.REWORK, by=by, note=note)
    request.reminded_at = request.decided_at  # this mail names the day too
    request.save(update_fields=["reminded_at", "updated_at"])
    mail = bed_mail(
        request,
        Purpose.ACCOMMODATION_REMINDER,
        due_date=partial(day_words, request.due_on or request.person.tournament.start_date),
        reason=lambda: _("Something is missing: %(note)s") % {"note": note},
    )
    return send_now(mail)


def reopen(request, *, by, due_on=None) -> None:
    """Open a settled ``request`` again: the volunteer can change it, by ``due_on`` when their day
    is over (else :class:`Refused`), and a confirmed bed is free until it is confirmed again. No
    e-mail goes out."""
    _new_day(request, due_on)
    decide(request, State.FORM, by=by)


def may_become(request, state) -> bool:
    """Whether ``request`` can go to ``state``: the waiting list from an answer to confirm, no bed
    from everything that is not settled without one."""
    if state == WAITING_LIST:
        return request.state == State.ASKED
    return state == NONE and request.state not in (State.DECLINED, State.NOT_NEEDED)


def _reason(state) -> str:
    if state == WAITING_LIST:
        return _(
            "All volunteer beds are taken at the moment, so we have put you on the waiting list "
            "for a bed. We'll email you if one becomes free. Until then, please book a room with "
            "free cancellation."
        )
    return _("We can't offer you a volunteer bed, so please book a room of your own.")


def draft(request, state) -> tuple[str, str, str]:
    """``(language, subject, html)`` of the email to edit, with the reason written out."""
    language, subject, html = editable_text(request.person, Purpose.BED_WAITLISTED)
    with translation.override(language):
        reason = _reason(state)
    return language, subject.replace("${reason}", reason), html.replace("${reason}", escape(reason))


def give_none(request, state, *, by, text=None) -> bool:
    """Put ``request`` in ``state``, which holds no bed, and send ``text`` (the subject and the
    html as edited; None: no email). Returns whether an email went out. Raises :class:`Refused` for
    a request that cannot go there."""
    if not may_become(request, state):
        raise Refused("This request can't be changed like that any more.")
    person = request.person
    decide(request, state, by=by)
    if text is None:
        return False
    subject, html = text
    return send_now(
        compose(
            person.tournament,
            Purpose.BED_WAITLISTED,
            reader=person,
            subject=subject,
            html=html,
            language=editable_text(person, Purpose.BED_WAITLISTED)[0],
            applicant=person,
            page=BED_PAGE,
        )
    )
