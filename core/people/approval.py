"""Where a volunteer application moves when someone decides it (issue #686, shape 1).

:func:`plan` is the whole transition table as a pure function: it gives the next state of an
application, or raises :class:`Refused` with the reason for the decider. :func:`record` writes
that state and its step in the decision log, and refuses when the application changed since
``plan`` read it. Regular mode: one approval accepts. International mode: an approval holds the
application until another volunteer of the other side confirms, or the hold runs out
(:func:`expire_holds`). A veto rejects it until the side that vetoed lifts it.

Who holds which side is :mod:`core.people.approvers`; this module does not import it.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db import transaction

from core.people.approval_models import ApplicationDecision, ApprovalMode, Side
from core.people.models import Person
from core.people.service import set_status

A = ApplicationDecision.Action
S = Person.Status

DECIDED = "This application is already decided."
STALE = "Someone else decided this application in the meantime. Look at it again."


class Refused(Exception):
    """A decision the table does not allow. The message is the decider's reason."""


class Rejected(Exception):
    """A person whose application was declined may not apply again."""


def _state(person) -> tuple:
    return (person.status, person.held_side, person.vetoed_side, person.hold_until)


@dataclass(frozen=True)
class Move:
    """The state an application moves to: its status, its two sides and the hold's end."""

    status: str
    held_side: str
    vetoed_side: str
    hold_until: datetime | None
    side: str  # the side of the step, "" in regular mode
    action: str  # an ApplicationDecision.Action value
    was: tuple  # the state the move was planned from (:func:`record` checks it still holds)


def _pick(pool) -> str:
    """The side to act for, the local one first; "" when the pool holds neither. ``pool`` holds
    side values (strings), not enum members: a TextChoices member does not hash as its value."""
    for side in (Side.LOCAL.value, Side.INTERNATIONAL.value):
        if side in pool:
            return side
    return ""


def plan(
    person,
    action,
    *,
    mode,
    sides=frozenset(),
    peer=False,
    same_user=False,
    now,
    hold_hours,
) -> Move:
    """The move ``action`` makes on ``person``.

    ``sides``: the sides of the decider (:func:`core.people.approvers.approver_sides`); a decider
    with none is no approver. ``peer``: a volunteer who may only approve a Waiting application
    (never vetoes, lifts or confirms). ``same_user``: the decider's own approval holds the
    application (they may not confirm it).
    """
    held, vetoed = person.held_side, person.vetoed_side
    status = person.status
    international = mode == ApprovalMode.INTERNATIONAL
    was = _state(person)

    def to(status, held_side="", vetoed_side="", hold_until=None, *, side="", step=action):
        return Move(status, held_side, vetoed_side, hold_until, side, step, was)

    if action == A.HOLD_EXPIRED:
        if status != S.HELD or person.hold_until is None or now < person.hold_until:
            raise Refused("The hold has not run out yet.")
        return to(S.APPROVED)

    if peer:
        if action != A.PEER_APPROVE or status != S.APPLIED:
            raise Refused("Volunteers may only approve a waiting application.")
        return to(S.APPROVED)
    if action == A.PEER_APPROVE or not sides:
        raise Refused("Only the approvers can decide this application.")
    hold = now + timedelta(hours=hold_hours)

    if action == A.APPROVE:
        if status == S.APPLIED:
            if not international:
                return to(S.APPROVED)
            side = _pick(sides)
            return to(S.HELD, side, hold_until=hold, side=side)
        if status != S.HELD:
            raise Refused(DECIDED)
        if not international:
            # Held from before the tournament left the international mode: one approval accepts.
            return to(S.APPROVED, step=A.CONFIRM)
        side = _pick(sides - {held})
        if not side:
            raise Refused("Only a volunteer of the other side can confirm it.")
        if same_user:
            raise Refused("The volunteer who approved it cannot confirm it.")
        return to(S.APPROVED, side=side, step=A.CONFIRM)

    if action == A.VETO:
        if status not in (S.APPLIED, S.HELD):
            raise Refused(DECIDED)
        side = _pick((sides - {held}) or sides) if international else ""
        return to(S.DECLINED, held, side, side=side)

    if action == A.LIFT_VETO:
        if status != S.DECLINED:
            raise Refused("Only a rejected application can have its veto lifted.")
        if international and vetoed and vetoed not in sides:
            raise Refused("Only the side that vetoed it can lift the veto.")
        if held:
            return to(S.HELD, held, hold_until=hold, side=vetoed)
        return to(S.APPLIED, side=vetoed)

    raise Refused("Unknown decision.")


def record(person, move: Move, *, actor, warnings=()) -> ApplicationDecision:
    """Save ``move`` on ``person`` and log it, returning the log row.

    The person's row is locked and read again first. If it is no longer in the state ``move``
    was planned from, someone else decided it in the meantime: the move is :class:`Refused` and
    nothing is written, so of two people deciding at once only one succeeds. The status goes
    through :func:`core.people.service.set_status` (reviewer rows follow; leaving Rejected
    cancels the open rejection notice). A veto leaves its row as a pending rejection notice.
    """
    with transaction.atomic():
        current = Person.objects.select_for_update().get(pk=person.pk)
        if _state(current) != move.was:
            raise Refused(STALE)
        set_status(
            person,
            move.status,
            by=actor,
            held_side=move.held_side,
            vetoed_side=move.vetoed_side,
            hold_until=move.hold_until,
        )
        return ApplicationDecision.objects.create(
            person=person,
            actor=actor,
            action=move.action,
            side=move.side,
            warnings=list(warnings),
            notice_state=(ApplicationDecision.NoticeState.PENDING if move.action == A.VETO else ""),
        )


def held_by(person) -> int | None:
    """The id of the user whose approval holds ``person``'s application: the actor of its last
    approve step. None for an application nobody holds."""
    if person.status != S.HELD:
        return None
    return (
        person.application_decisions.filter(action=A.APPROVE)
        .order_by("-created_at", "-id")
        .values_list("actor_id", flat=True)
        .first()
    )


def hold_steps(people) -> dict[int, ApplicationDecision]:
    """``{person id: last approve step}`` for the Held among ``people``, with its actor, in one
    query: the step that holds each one (its actor is :func:`held_by`)."""
    held = [person.pk for person in people if person.status == S.HELD]
    if not held:
        return {}
    steps = ApplicationDecision.objects.filter(person__in=held, action=A.APPROVE)
    # The last approve step wins.
    return {
        step.person_id: step for step in steps.select_related("actor").order_by("created_at", "id")
    }


def accept_sports(person, disciplines=()) -> None:
    """Set the sports an accepted ``person`` helps with. A person with no sport yet gets the one
    sport their application is for (``Person.wished_sports``) and ``disciplines`` (when there is
    exactly one); ``disciplines`` (a join link's) are added either way."""
    current = person.discipline_list
    if not current:
        sports = person.wished_sports() | set(disciplines)
        current = [sports.pop()] if len(sports) == 1 else []
    person.set_disciplines([*current, *disciplines])
    person.save(update_fields=["league_type", "disciplines"])


def expire_holds(tournament, now) -> list[ApplicationDecision]:
    """Accept each Held application of ``tournament`` whose hold ran out with no decision from
    the other side, with no actor and no roles: those are given by hand. Returns the decision
    recorded for each (its ``person`` is the one accepted)."""
    decisions = []
    expired = Person.objects.filter(tournament=tournament, status=S.HELD, hold_until__lte=now)
    for person in expired.select_related("join_link").order_by("hold_until", "id"):
        move = plan(
            person,
            A.HOLD_EXPIRED,
            mode=tournament.approval_mode,
            now=now,
            hold_hours=tournament.approval_hold_hours,
        )
        decisions.append(record(person, move, actor=None))
        accept_sports(person, person.join_link.join_disciplines if person.join_link_id else ())
    return decisions
