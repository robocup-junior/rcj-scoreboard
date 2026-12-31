"""An accepted volunteer did not show up. Unlike a deletion (``core.people.retract``) the
application stays: it becomes withdrawn, so the volunteer is off every list of accepted ones, and
a :class:`~core.people.onsite_models.NoShow` keeps when, by whom, the reason and whether they said
so in advance. Their seats, their roles and their place on the LOC are freed as a deletion frees
them. A confirmed bed stays theirs until somebody frees it on the Accommodation page; a request
nobody confirmed goes.

:func:`undo` accepts them again and gives the roles back. Seats may be someone
else's by then, so they stay free, and organizers add them to the LOC again by hand. Someone who
is no longer withdrawn (they applied again, or got a role) only loses the record.

The callers hold the tournament lock (``core.archive.lock_tournament``).
"""

from django.core.exceptions import ValidationError
from django.db import transaction

from core.models import Role
from core.people.accommodation import State as BedState
from core.people.accommodation import request_of
from core.people.accommodation import withdraw as drop_bed
from core.people.approvers import leave_loc
from core.people.availability import day_picks
from core.people.models import Person
from core.people.onsite import first_day, no_show_due
from core.people.onsite_models import NoShow
from core.people.retract import helped, release_future_seats
from core.people.service import give_role, set_status, take_role


class NoShowRefused(Exception):
    """The volunteer cannot be marked; the message says why."""


def refusal(person, now=None) -> str:
    """Why ``person`` cannot be marked as a no-show; empty when they can."""
    name, tournament = person.full_name, person.tournament
    if person.status != Person.Status.APPROVED:
        return f"{name} is not an accepted volunteer."
    if not tournament.checkin_enabled:
        return "Check-in is off for this tournament."
    if work := helped(person, planned=False):
        return f"{name} has helped at this tournament ({'; '.join(work)})."
    if not no_show_due(tournament, first_day(tournament, day_picks(person)), now):
        return f"{name} can be marked as a no-show from the day after their first day."
    return ""


def mark(person, *, reason: str, told_us: bool, by) -> NoShow:
    """Record that ``person`` did not show up. Raises :class:`NoShowRefused`, and changes
    nothing, when they cannot be marked."""
    from core.team_events.models import TeamEventReferee
    from soccer.referees.assignments import AssignmentError

    if why := refusal(person):
        raise NoShowRefused(why)
    try:
        with transaction.atomic():
            release_future_seats(person)
            TeamEventReferee.objects.filter(referee__person=person).delete()
            roles = [a.role for a in person.assignments.select_related("role").order_by("pk")]
            for role in roles:
                take_role(person, role)
            bed = request_of(person)
            if bed is not None and bed.state != BedState.CONFIRMED:
                drop_bed(person)
            set_status(person, Person.Status.WITHDRAWN, by=by)
            leave_loc(person)
            # One from before stays when they were accepted again some other way.
            NoShow.objects.filter(person=person).delete()
            return NoShow.objects.create(
                person=person,
                reason=reason,
                told_us=told_us,
                had_account=person.user_id is not None,
                by=by,
                role_ids=[role.pk for role in roles],
            )
    except (AssignmentError, ValidationError) as exc:
        raise NoShowRefused(" ".join(getattr(exc, "messages", [str(exc)]))) from exc


def undo(no_show, *, by) -> bool:
    """Delete the record. Who is still withdrawn is accepted again, with the roles they had that
    still exist; returns whether they were."""
    person = no_show.person
    back = person.status == Person.Status.WITHDRAWN
    with transaction.atomic():
        if back:
            set_status(person, Person.Status.APPROVED, by=by)
            for role in Role.objects.filter(tournament=person.tournament, pk__in=no_show.role_ids):
                give_role(person, role, by=by)
        no_show.delete()
    return back
