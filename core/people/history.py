"""The tournaments in the scoreboard a volunteer helped at before.

The list follows the account and belongs to the saved profile (``core.people.profile``): someone
who applied without an account has none at a later tournament, and deleting the profile
(:func:`forget`) leaves the list nothing to hang on.
"""

from collections import defaultdict
from dataclasses import dataclass

from django.utils import timezone

from core.activity.audit import audit_context
from core.people.models import Person
from core.people.names import shown_role_label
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
    rows = Person.objects.filter(tournament__start_date__lte=timezone.localdate())
    if before is not None:
        rows = rows.filter(tournament__start_date__lt=before)
    if public_only:
        rows = rows.filter(tournament__is_public=True)
    if other_than is not None:
        rows = rows.exclude(tournament=other_than)
    for person in (
        rows.filter(user__in=list(kept), status=Person.Status.APPROVED)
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


def mark_history(people, tournament) -> None:
    """Set on each of ``people`` of ``tournament`` their ``earlier_tournaments``, for the staff who
    read their application: only the public ones, as a private one is not theirs to know of."""
    users = [person.user_id for person in people if person.user_id]
    span = {"before": tournament.start_date, "other_than": tournament, "public_only": True}
    earlier = earlier_tournaments(users, **span) if users else {}
    for person in people:
        person.earlier_tournaments = earlier.get(person.user_id, [])


def forget(user) -> None:
    """Delete ``user``'s profile. The caller holds ``core.people.profile.lock_account``."""
    with audit_context(additional_data={"reason": "the volunteer deleted their profile"}):
        VolunteerProfile.objects.filter(user=user).delete()
