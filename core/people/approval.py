"""Where a volunteer application moves when someone decides it (issue #686, shape 1).

:func:`plan` is the whole transition table as a pure function: it gives the next state of an
application, or raises :class:`Refused` with the reason for the decider. :func:`record` writes
that state and its step in the decision log. Regular mode: one approval accepts. International
mode: an approval holds the application until a volunteer of the other side confirms, or the
hold runs out (:data:`ApplicationDecision.Action.HOLD_EXPIRED`). A veto rejects it until the side
that vetoed lifts it.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from core.people.approval_models import ApplicationDecision, ApprovalMode, Side
from core.people.models import Person
from core.people.service import set_status

A = ApplicationDecision.Action
S = Person.Status


class Refused(Exception):
    """A decision the table does not allow. The message is the decider's reason."""


class Rejected(Exception):
    """A person whose application was declined may not apply again."""


@dataclass(frozen=True)
class Move:
    """The state an application moves to: its status, its two sides and the hold's end."""

    status: str
    held_side: str
    vetoed_side: str
    hold_until: datetime | None
    side: str  # the side of the step, "" in regular mode
    action: str  # an ApplicationDecision.Action value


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
    approver=False,
    same_user=False,
    now,
    hold_hours,
) -> Move:
    """The move ``action`` makes on ``person``.

    ``sides``: the sides of the decider (:func:`core.people.approvers.approver_sides`).
    ``peer``: a volunteer who may only approve a Waiting application (never vetoes or comments).
    ``approver``: an organizer, a committee member or an approval-group member.
    ``same_user``: the decider approved the application last (they may not confirm it).
    """
    held, vetoed = person.held_side, person.vetoed_side
    status = person.status
    international = mode == ApprovalMode.INTERNATIONAL

    if action == A.HOLD_EXPIRED:
        if status != S.HELD or person.hold_until is None or now < person.hold_until:
            raise Refused("The hold has not run out yet.")
        return Move(S.APPROVED, "", "", None, "", action)

    if peer:
        if action != A.PEER_APPROVE or status != S.APPLIED:
            raise Refused("Volunteers may only approve a waiting application.")
        return Move(S.APPROVED, "", "", None, "", action)
    if action == A.PEER_APPROVE or not approver:
        raise Refused("Only the approvers can decide this application.")

    if action == A.APPROVE:
        if status == S.APPLIED:
            if not international:
                return Move(S.APPROVED, "", "", None, "", A.APPROVE)
            side = _pick(sides)
            if not side:
                raise Refused("You have no side to approve this application for.")
            return Move(S.HELD, side, "", now + timedelta(hours=hold_hours), side, A.APPROVE)
        if status == S.HELD:
            if same_user:
                raise Refused("The volunteer who approved it cannot confirm it.")
            side = ""
            if international:
                side = _pick(sides - {held})
                if not side:
                    raise Refused("Only a volunteer of the other side can confirm it.")
            return Move(S.APPROVED, "", "", None, side, A.CONFIRM)
        raise Refused("This application is already decided.")

    if action == A.VETO:
        if status not in (S.APPLIED, S.HELD):
            raise Refused("This application is already decided.")
        side = ""
        if international:
            side = _pick((sides - {held}) or sides)
            if not side:
                raise Refused("You have no side to decline this application for.")
        return Move(S.DECLINED, held, side, None, side, action)

    if action == A.LIFT_VETO:
        if status != S.DECLINED:
            raise Refused("Only a rejected application can have its veto lifted.")
        if vetoed and vetoed not in sides:
            raise Refused("Only the side that vetoed it can lift the veto.")
        if held:
            return Move(S.HELD, held, "", now + timedelta(hours=hold_hours), vetoed, action)
        return Move(S.APPLIED, "", "", None, vetoed, action)

    raise Refused("Unknown decision.")


def record(person, move: Move, *, actor, warnings=()) -> None:
    """Save ``move`` on ``person`` and log it. An approval's sides are cleared; the status goes
    through :func:`core.people.service.set_status` (its reviewer rows follow)."""
    person.held_side, person.vetoed_side = move.held_side, move.vetoed_side
    person.hold_until = move.hold_until
    person.save(update_fields=["held_side", "vetoed_side", "hold_until"])
    set_status(person, move.status, by=actor)
    ApplicationDecision.objects.create(
        person=person,
        actor=actor,
        action=move.action,
        side=move.side,
        warnings=list(warnings),
        notice_state=(ApplicationDecision.NoticeState.PENDING if move.action == A.VETO else ""),
    )
