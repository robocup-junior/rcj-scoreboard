"""The tournaments in the scoreboard a volunteer helped at before, and where they did not show up.

Both follow the account, so someone who applied without one has neither at a later tournament.
A no-show stays where it was recorded when they had no account then, also if they get one later.
The list belongs to the saved profile (``core.people.profile``). Deleting the profile ends both:
the list has nothing to hang on, and the no-show records are deleted (:func:`forget`). Someone
without a profile asks the organizers of that tournament, who undo the no-show.

A no-show is for a person to weigh, so it changes nothing by itself. Organizers, execs and the LOC
see it with its reason; league committees and the volunteer do not. One from a private tournament
is for organizers and execs only.
"""

from collections import defaultdict
from dataclasses import dataclass

from django.utils import timezone

from core.activity.audit import audit_context
from core.people.models import Person
from core.people.names import shown_role_label
from core.people.onsite_models import NoShow
from core.people.profile import VolunteerProfile


@dataclass(frozen=True)
class Earlier:
    """One earlier tournament of a volunteer, with the labels of the roles they had."""

    tournament: object
    roles: list[str]


def earlier_tournaments(
    user_ids, *, before=None, other_than=None, public_only=False
) -> dict[int, list[Earlier]]:
    """``{user id: earlier tournaments}``, the latest first: those that have started (and, with
    ``before``, started before that day) at which they were an accepted volunteer
    (``public_only``: of a public tournament). Only for those of ``user_ids`` with a saved
    profile."""
    kept = VolunteerProfile.objects.filter(user__in=user_ids).values_list("user_id", flat=True)
    found = defaultdict(list)
    for person in (
        _started(Person.objects, "", before, other_than, public_only)
        .filter(user__in=list(kept), status=Person.Status.APPROVED)
        .select_related("tournament")
        .prefetch_related("assignments__role__league")
        .order_by("-tournament__start_date", "tournament__name")
    ):
        labels = [
            str(shown_role_label(assignment.role, person.tournament))
            for assignment in person.assignments.all()
        ]
        found[person.user_id].append(Earlier(person.tournament, labels))
    return dict(found)


def earlier_no_shows(user_ids, *, before, other_than) -> dict[int, list[NoShow]]:
    """``{user id: no-shows}`` recorded while they had an account, at the tournaments that
    started before ``before``."""
    found = defaultdict(list)
    for row in (
        _started(NoShow.objects, "person__", before, other_than, public_only=False)
        .filter(person__user__in=user_ids, had_account=True)
        .select_related("person__tournament")
        .order_by("-person__tournament__start_date")
    ):
        found[row.person.user_id].append(row)
    return dict(found)


def _started(rows, path, before, other_than, public_only):
    day = f"{path}tournament__start_date"
    rows = rows.filter(**{f"{day}__lte": timezone.localdate()})
    if before is not None:
        rows = rows.filter(**{f"{day}__lt": before})
    if public_only:
        rows = rows.filter(**{f"{path}tournament__is_public": True})
    if other_than is not None:
        rows = rows.exclude(**{f"{path}tournament": other_than})
    return rows


def mark_history(people, tournament, sees_no_shows, sees_private) -> None:
    """Set on each of ``people`` of ``tournament`` their ``earlier_tournaments`` and, for whom
    ``sees_no_shows(person)`` allows it, their ``earlier_no_shows``, for the staff who read their
    application: at the public ones, and the no-shows at private ones too where
    ``sees_private(person)`` allows it."""
    users = [person.user_id for person in people if person.user_id]
    span = {"before": tournament.start_date, "other_than": tournament}
    earlier = earlier_tournaments(users, public_only=True, **span) if users else {}
    asked = [person.user_id for person in people if person.user_id and sees_no_shows(person)]
    missed = earlier_no_shows(asked, **span) if asked else {}
    for person in people:
        person.earlier_tournaments = earlier.get(person.user_id, [])
        rows = missed.get(person.user_id, []) if sees_no_shows(person) else []
        person.earlier_no_shows = [
            row for row in rows if row.person.tournament.is_public or sees_private(person)
        ]


def forget(user) -> None:
    """Delete ``user``'s profile and with it their no-show records, whichever tournament they are
    from. The caller holds ``core.people.profile.lock_account``."""
    with audit_context(additional_data={"reason": "the volunteer deleted their profile"}):
        VolunteerProfile.objects.filter(user=user).delete()
        for row in NoShow.objects.filter(person__user=user):
            row.delete()
