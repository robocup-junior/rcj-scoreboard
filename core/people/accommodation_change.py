"""The wait of a change the LOC made to a bed confirmed by all it needs (Shape 4). The change
takes its beds from the moment the LOC saves it (``core.people.accommodation.confirm``) and
waits for the international side, which cannot stop it: it can confirm it now, and after the
tournament's hold hours (``Tournament.approval_hold_hours``) the change is final by itself.
Either way "Accommodation confirmed" goes out again when the nights changed."""

import datetime
from html import escape

from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import override

from core.mail.volunteer_texts import queue, send_now
from core.people.accommodation import (
    Confirmed,
    Refused,
    State,
    apply_change,
    confirmed_mail,
    night_words,
)
from core.people.accommodation_models import AccommodationBlock, AccommodationRequest
from core.people.approval_models import Side


def final_at(request, tournament) -> datetime.datetime | None:
    """When the change waiting on ``request`` is final by itself; None while none waits."""
    if request.changed_at is None:
        return None
    return request.changed_at + datetime.timedelta(hours=tournament.approval_hold_hours)


def confirm_change(request, *, side, by) -> Confirmed:
    """The international side confirms the change waiting on ``request`` now. Refused for the
    LOC, and when none waits (it was final already, or the LOC took it back)."""
    if side != Side.INTERNATIONAL:
        raise Refused(_("Only the international side confirms a change the LOC made."))
    if request.state != State.CONFIRMED or request.changed_at is None:
        raise Refused(_("No change of this bed waits for the international side."))
    request.international_by, request.international_at = by, timezone.now()
    if not apply_change(request):
        return Confirmed(final=True)
    return Confirmed(final=True, mailed=send_now(confirmed_mail(request)))


def moved_message(tournament, request_pk, was_pk) -> tuple[AccommodationRequest, str, str] | None:
    """The message the LOC starts from after a change of only the block (it sends no e-mail):
    ``(request, subject, HTML body)`` saying the bed of the confirmed request ``request_pk`` in
    ``tournament`` was in the block ``was_pk`` and is now in its own. None when either is not
    there, or the bed is in that block."""
    request = (
        AccommodationRequest.objects.filter(
            pk=request_pk, person__tournament=tournament, state=State.CONFIRMED
        )
        .select_related("person", "block")
        .first()
    )
    was = AccommodationBlock.objects.filter(pk=was_pk, tournament=tournament).first()
    if request is None or was is None or request.block_id in (None, was.pk):
        return None
    name = escape(tournament.name)
    with override("en"):  # a mail to somebody else than the reader of the page
        nights = night_words(request.confirmed_nights, long=True)
    body = (
        f"<p>Hi {escape(request.person.first_name)},</p>"
        f"<p>Your bed at <strong>{name}</strong> was in {escape(was.name)} and is now in "
        f"{escape(request.block.name)}. Your nights stay the same: {nights}.</p>"
    )
    return request, f"Your bed moved - {tournament.name}", body  # not translated


def settle_changes(tournament, now) -> int:
    """Make final each change in ``tournament`` that waited its hold hours, queueing the e-mail
    when the nights changed (once per change). Returns how many were made final."""
    due = AccommodationRequest.objects.filter(
        person__tournament=tournament,
        state=State.CONFIRMED,
        changed_at__lte=now - datetime.timedelta(hours=tournament.approval_hold_hours),
    ).select_related("person__tournament")
    settled = 0
    for request in due:
        key = f"accommodation-change:{request.pk}:{request.changed_at.isoformat()}"
        if apply_change(request):
            queue(confirmed_mail(request, dedupe_key=key))
        settled += 1
    return settled
