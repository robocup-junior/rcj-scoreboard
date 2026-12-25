"""The decisions on a request for a bed: confirm, change, send back, decline, undo.

In the regular approval mode everyone is the LOC, and its confirmation is final. In the
international mode a bed needs the LOC and the international side, in either order, unless the role
of the volunteer's block says "LOC confirms beds alone" (``Ledger.loc_alone``). The final
confirmation sends the saved text "Accommodation confirmed". A confirmation with other nights or
another block than the other side's clears that side's. A confirmation that puts a block (at any
level) or the total over its beds asks the LOC first (:class:`NeedsConfirm`) and is refused to
the international side.

Only the LOC changes a bed confirmed by all it needs. When the LOC confirms it alone the change
is final at once; else it takes the beds at once and waits for the international side, which
cannot stop it: it can confirm it now (:func:`confirm_change`), and after the tournament's hold
hours (``Tournament.approval_hold_hours``) the change is final by itself (:func:`settle_changes`).
Until then the volunteer sees the bed as it was. A final change of the nights sends
"Accommodation confirmed" again.
"""

import datetime
from collections.abc import Callable
from dataclasses import dataclass
from html import escape

from django.utils import timezone

from core.mail.models import MailTemplate, OutboundEmail
from core.mail.volunteer_texts import address, queue, send_on_commit, volunteer_mail
from core.people.accommodation import (
    State,
    clear_decision,
    current_nights,
    drop_change,
    night_words,
    nights_count,
)
from core.people.accommodation_beds import Ledger, named_blocks
from core.people.accommodation_models import AccommodationBlock, AccommodationRequest
from core.people.approval_models import Side


class Refused(Exception):
    """A decision the rules do not allow; the message says why, to the confirmer."""


class NeedsConfirm(Exception):
    """A confirmation that goes over the beds: the LOC confirms it again with ``override`` set
    to :attr:`text`. ``lines``: one per block (or the total) and night over."""

    def __init__(self, lines):
        self.lines = lines
        super().__init__(self.text)

    @property
    def text(self) -> str:
        return "; ".join(self.lines)


_KEEP = object()


@dataclass(frozen=True)
class Confirmed:
    """What :func:`confirm` did: ``final`` when the bed is now confirmed by all it needs,
    ``mails`` when an e-mail about it goes out once the transaction commits, ``moved`` when a
    change of only the block moved the bed (no e-mail goes out for it)."""

    final: bool
    mails: bool = False
    moved: bool = False


def confirmed_mail(request, *, dedupe_key=None) -> OutboundEmail:
    """The unsaved "Accommodation confirmed" mail of ``request``, naming its confirmed nights
    (``${nights}``)."""
    person = request.person
    return volunteer_mail(
        person.tournament,
        MailTemplate.Purpose.ACCOMMODATION_CONFIRMED,
        to=address(person),
        applicant=person,
        page="tournament:volunteer_accommodation",
        dedupe_key=dedupe_key,
        nights=nights_count(request.confirmed_nights),
    )


def _refusal(request, side, move) -> str:
    """Why ``side`` may not do ``move`` (of :func:`moves`) to ``request``; empty when it may."""
    if move == "confirm_change":
        if side != Side.INTERNATIONAL:
            return "Only the international side confirms a change the LOC made."
        if request.state != State.CONFIRMED or request.changed_at is None:
            return "No change of this bed waits for the international side."
    elif side != Side.LOCAL:
        if request.state == State.CONFIRMED:
            return "The LOC confirmed this bed. Only the LOC can change it now."
        if move == "undo" and request.state == State.CONFIRMED_LOCAL:
            return "The LOC confirmed this bed. You can confirm or decline it."
    return ""


def _guard(request, side, move):
    if refusal := _refusal(request, side, move):
        raise Refused(refusal)


def moves(request, side, ledger) -> frozenset[str]:
    """What the page offers ``side`` to do to ``request``: what the rules allow and what would
    change something."""
    useful = {
        "confirm": ledger.waits_for(request, side)
        or request.state in (State.REWORK, State.DECLINED),
        "change": request.state == State.CONFIRMED,
        "confirm_change": True,
        "decline": request.state != State.DECLINED,
        "undo": request.state != State.ASKED,
    }
    return frozenset(m for m, offer in useful.items() if offer and not _refusal(request, side, m))


def confirm(
    request,
    *,
    side,
    by,
    nights=None,
    block=_KEEP,
    note="",
    ledger=None,
    override="",
    then: Callable[[bool], None] | None = None,
) -> Confirmed:
    """Confirm ``request`` for ``side``, with the ``nights`` and ``block`` (a block pk, None
    when the tournament has none) a confirmer changed; the nights default to those it is about
    (the other side's, when it confirmed first). Raises :class:`Refused` when the rules say no,
    and :class:`NeedsConfirm` when the LOC goes over the beds without ``override`` naming each
    bed over as the question did. ``then`` is told whether the e-mail it causes
    (:attr:`Confirmed.mails`) went out."""
    _guard(request, side, "confirm")
    ledger = ledger or Ledger(request.person.tournament)
    nights = current_nights(request) if nights is None else sorted(nights)
    block_id = ledger.block_of.get(request.pk) if block is _KEEP else block
    lines = ledger.over(request, block_id, nights)
    if lines and side != Side.LOCAL:
        raise Refused(f"{'; '.join(lines)}. Only the LOC can confirm more beds than there are.")
    if lines and override != "; ".join(lines):
        raise NeedsConfirm(lines)
    if side == Side.LOCAL:
        named = named_blocks([request.person_id])
        request.role_blocks_seen = sorted(named.get(request.person_id, ()))
    if request.state == State.CONFIRMED:
        return _change(
            request, ledger, by=by, nights=nights, block_id=block_id, note=note, then=then
        )
    was = request.state
    same = (nights, block_id) == (request.confirmed_nights, request.block_id)
    request.confirmed_nights, request.block_id, request.decision_note = nights, block_id, note
    now = timezone.now()
    if side == Side.LOCAL:
        request.decided_by, request.decided_at = by, now
        other = was == State.CONFIRMED_INTERNATIONAL and same
        final = other or ledger.loc_alone(request, block_id)
        request.state = State.CONFIRMED if final else State.CONFIRMED_LOCAL
        if was == State.CONFIRMED_INTERNATIONAL and not same:
            request.international_by = request.international_at = None
    else:
        request.international_by, request.international_at = by, now
        final = was == State.CONFIRMED_LOCAL and same
        request.state = State.CONFIRMED if final else State.CONFIRMED_INTERNATIONAL
        if was == State.CONFIRMED_LOCAL and not same:
            request.decided_by = request.decided_at = None
    request.save()
    if final:
        send_on_commit(confirmed_mail(request), then)
    return Confirmed(final=final, mails=final)


def _change(request, ledger, *, by, nights, block_id, note, then) -> Confirmed:
    """The LOC changes a bed confirmed by all it needs. The same nights and block as now: any
    change waiting is dropped. The same nights in another block: final at once, with no
    e-mail, as no night's yes or no changes (the LOC tells the volunteer itself). Else the
    change is final at once when the LOC confirms it alone, and otherwise waits for the
    international side (:func:`settle_changes`), taking the beds meanwhile.
    Saving it again unchanged (a new note) keeps its hold time."""
    now = timezone.now()
    if (nights, block_id) == (request.confirmed_nights, request.block_id):
        drop_change(request)
        request.decision_note, request.decided_by, request.decided_at = note, by, now
        request.save()
        return Confirmed(final=True)
    if nights == request.confirmed_nights:
        drop_change(request)
        request.block_id, request.decision_note = block_id, note
        request.decided_by, request.decided_at = by, now
        request.save()
        return Confirmed(final=True, moved=True)
    again = request.changed_at is not None and (nights, block_id) == (
        request.change_nights,
        request.change_block_id,
    )
    request.change_nights, request.change_block_id, request.change_note = nights, block_id, note
    request.changed_by, request.changed_at = by, request.changed_at if again else now
    if ledger.loc_alone(request, block_id):
        changed = apply_change(request)
        if changed:
            send_on_commit(confirmed_mail(request), then)
        return Confirmed(final=True, mails=changed)
    request.save()
    return Confirmed(final=False)


def apply_change(request) -> bool:
    """Make the change waiting on ``request`` final and save it: its nights, block and note are
    the bed's, decided by the LOC member who made it. Returns whether the nights changed; the
    caller then tells the volunteer (:func:`confirmed_mail`)."""
    changed = request.change_nights != request.confirmed_nights
    request.confirmed_nights, request.block_id = request.change_nights, request.change_block_id
    request.decision_note = request.change_note
    request.decided_by, request.decided_at = request.changed_by, request.changed_at
    drop_change(request)
    request.save()
    return changed


def _decide(request, state, *, side, by, note):
    _guard(request, side, "decline")
    clear_decision(request)
    request.state, request.decision_note = state, note
    request.decided_by, request.decided_at = by, timezone.now()
    request.save()


def send_back(request, *, side, by, note):
    """Send ``request`` back to the volunteer with ``note``; their next save asks again."""
    _decide(request, State.REWORK, side=side, by=by, note=note)


def decline(request, *, side, by):
    """Decline ``request``: it holds no bed any more."""
    _decide(request, State.DECLINED, side=side, by=by, note="")


def undo(request, *, side):
    """Take back the decisions on ``request``: it is asked again. The international side cannot
    take back the LOC's confirmation; it can decline the bed."""
    _guard(request, side, "undo")
    clear_decision(request)
    request.state = State.ASKED
    request.save()


# --- a change waiting for the international side ---


def final_at(request, tournament) -> datetime.datetime | None:
    """When the change waiting on ``request`` is final by itself; None while none waits."""
    if request.changed_at is None:
        return None
    return request.changed_at + datetime.timedelta(hours=tournament.approval_hold_hours)


def confirm_change(request, *, side, by, then: Callable[[bool], None] | None = None) -> Confirmed:
    """The international side confirms the change waiting on ``request`` now. Refused for the
    LOC, and when none waits (it was final already, or the LOC took it back). ``then`` is told
    whether the e-mail went out, as for :func:`confirm`."""
    _guard(request, side, "confirm_change")
    request.international_by, request.international_at = by, timezone.now()
    changed = apply_change(request)
    if changed:
        send_on_commit(confirmed_mail(request), then)
    return Confirmed(final=True, mails=changed)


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
    body = (
        f"<p>Hi {escape(request.person.first_name)},</p>"
        f"<p>Your bed at <strong>{name}</strong> was in {escape(was.name)} and is now in "
        f"{escape(request.block.name)}. Your nights stay the same: "
        f"{night_words(request.confirmed_nights, long=True)}.</p>"
    )
    return request, f"Your bed moved - {tournament.name}", body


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
