"""The wait of a change the LOC made to a bed confirmed by all it needs (Shape 4). The change
takes its beds from the moment the LOC saves it (``core.people.accommodation.confirm``) and
waits for the international side, which cannot stop it: it can confirm it now, and after the
tournament's hold hours (``Tournament.approval_hold_hours``) the change is final by itself.
Either way "Accommodation confirmed" goes out again when the nights changed."""

import datetime

from django.utils import timezone

from core.mail.volunteer_texts import queue, send_now
from core.people.accommodation import (
    Confirmed,
    Refused,
    State,
    apply_change,
    confirmed_mail,
)
from core.people.accommodation_models import AccommodationRequest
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
        raise Refused("Only the international side confirms a change the LOC made.")
    if request.state != State.CONFIRMED or request.changed_at is None:
        raise Refused("No change of this bed waits for the international side.")
    request.international_by, request.international_at = by, timezone.now()
    if not apply_change(request):
        return Confirmed(final=True)
    return Confirmed(final=True, mailed=send_now(confirmed_mail(request)))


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
