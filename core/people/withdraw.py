"""A volunteer withdraws, or an organizer withdraws them: the application gets the status
Withdrawn, and what hung on it goes: the roles, the seats still to come, the accommodation and the
place on the LOC. The application stays, so the volunteer can apply again; deleting the data is a
request of its own (``core.people.retract``). Someone who has already helped is not withdrawn."""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext

from core.mail.volunteer_texts import Purpose, volunteer_mail
from core.people.accommodation import withdraw as drop_bed
from core.people.approval import A, Refused, plan, record
from core.people.approvers import leave_loc
from core.people.retract import helped, helped_line, release_future_seats
from core.people.service import take_role


def withdraw(person, *, seat: str, actor, note: str = ""):
    """Withdraw ``person`` as ``actor`` deciding from ``seat`` (``core.people.approval``), and
    return the unsaved mail that tells them, with ``note`` as the reason. Raises
    :class:`~core.people.approval.Refused`, and changes nothing, when the step is not theirs or
    the volunteer has already helped. The caller holds the tournament lock and sends the mail
    once its transaction is done."""
    from core.team_events.models import TeamEventReferee
    from soccer.referees.assignments import AssignmentError

    move = plan(person, A.WITHDRAW, seat=seat)
    if work := helped(person):
        raise Refused(helped_line(person.full_name, work))
    try:
        with transaction.atomic():
            record(person, move, actor=actor, note=note)
            release_future_seats(person)
            # They helped with nothing yet, so every calendar item they referee is to come.
            TeamEventReferee.objects.filter(referee__person=person).delete()
            for assignment in person.assignments.select_related("role"):
                take_role(person, assignment.role)
            drop_bed(person)
            leave_loc(person)
    except (AssignmentError, ValidationError) as exc:
        raise Refused(" ".join(getattr(exc, "messages", [str(exc)]))) from exc

    def reason() -> str:
        if note:
            return gettext("Reason: %(reason)s") % {"reason": note}
        return gettext("You withdrew it yourself.") if actor == person.user else ""

    return volunteer_mail(
        person.tournament, Purpose.WITHDRAWN, reader=person, applicant=person, reason=reason
    )
