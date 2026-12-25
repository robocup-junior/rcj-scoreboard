"""Making the decision a page posted on a volunteer application: :func:`take_decision` checks
it against what the decider was shown, under the tournament lock, makes it
(``core.people.approval``) and sends its mail."""

from django.db import transaction

from core.archive import lock_tournament
from core.mail.volunteer_texts import acceptance_mails, send_now
from core.people.accommodation_beds import set_block
from core.people.applications import role_offer
from core.people.approval import (
    STEPS,
    A,
    Outcome,
    Refused,
    changed_message,
    decide,
    hold_roles,
    hold_steps,
    offer_changed_message,
    rights_changed_message,
    seen_state,
    step_name,
)
from core.people.approvers import PEER, Approver, notify_hold
from core.people.models import Person
from core.people.referee_answers import may_see_answers


def take_decision(user, person, step: str, *, seen: str, picked=None, block=None) -> Outcome:
    """Take ``step`` (a key of :data:`core.people.approval.STEPS`) on ``person``'s application
    as ``user``, all or nothing.

    ``step`` names the step the button showed and ``seen`` the application the form showed
    (:func:`core.people.approval.seen_state`). Who the user is to this application, and the step
    their decision takes, are worked out again under the tournament lock. When the
    application changed since (say a hold started while an approval dialog was open, or it was
    sent again with other wishes), what the user may do with it changed (their approver group,
    their roles or the peer switch: no step or another one), or a ticked role is no longer
    offered, the decision is :class:`Refused` with a message saying which: it would take a step
    the decider never saw. ``TournamentArchived`` when the tournament takes no change.

    The step that accepts gives the ``picked`` roles (posted ids, all of which the picker must
    still offer; None: no picker was posted, so the roles it starts with apply,
    :func:`core.people.applications.role_offer`) and counts the bed in the accommodation
    ``block`` (None: not asked; never for a peer). The applicant then gets one mail: the texts of
    the new roles, or the accepted text.

    An approval that starts a hold picks its roles the same way and needs at least one: they
    are kept on its step and given only if the hold runs out
    (:func:`core.people.approval.expire_holds`). Those a confirmation keeps are given as the first
    approver's. A hold and a veto mail the applicant nothing; a hold tells the other side."""
    action = STEPS[step]
    with transaction.atomic():
        tournament = lock_tournament(person.tournament_id)
        current = Person.objects.select_for_update(no_key=True).filter(pk=person.pk).first()
        if current is None:
            raise Refused(f"The application from {person.full_name} was already decided.")
        if seen != seen_state(current, tournament.approval_mode):
            raise Refused(changed_message(current))
        approver = Approver(user, tournament)
        kind = approver.kind(current)
        if kind is None:
            raise Refused(rights_changed_message(current))
        move = approver.move(current, action)
        if step_name(move) != step:
            raise Refused(rights_changed_message(current))
        # Read before ``decide`` accepts it: the step that started the hold.
        hold = hold_steps([current]).get(current.pk) if move.action == A.CONFIRM else None
        roles = _picked(approver, current, hold, picked) if action == A.APPROVE else ()
        outcome = decide(
            current,
            move,
            actor=user,
            roles=roles,
            hold=hold,
            sees_answers=may_see_answers(approver.staff),
            warns=kind != PEER,
        )
        if outcome.held:
            notify_hold(current, outcome.decision)
        elif outcome.accepted and kind != PEER and block is not None:
            set_block(current, block)
    if outcome.accepted:
        for mail in acceptance_mails(current, outcome.newly):
            send_now(mail)
    return outcome


def _picked(approver, person, hold, picked) -> list:
    """The roles of the ids ``picked``, or those the picker starts with when it is None.
    :class:`Refused` when the picker does not offer one: it was deleted, it is no longer the
    decider's to give, or a crafted post adds it."""
    held = hold_roles(approver.tournament, [hold]).get(person.pk, []) if hold else []
    offer = role_offer(approver, person, held)
    if picked is None:
        return offer.ticked
    ids = set(picked)
    if not ids <= {str(role.pk) for role in offer.roles}:
        raise Refused(offer_changed_message(person))
    return [role for role in offer.roles if str(role.pk) in ids]
