"""Who holds a role without meeting what it asks for, as one viewer may see it (#696).

:class:`RoleShortfalls` is the one source of the volunteer to-do (``core.people.todo``), the "!"
next to a volunteer's name (``{% role_mark %}``) and the calendar's marks, so they always agree.

Only a value the person gave that is too low counts. One they have not given shows on their page
and when the role is given (``core.people.role_rules``): most people leave some fields empty.

A warning tells a person's age or level, so only those who decide on the role see it: the
organizers, and the committee of the role's sport for that sport's roles.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from functools import cached_property

from django.db.models import Prefetch
from django.utils.translation import override

from core.people.models import Person, Role, RoleAssignment
from core.people.role_edit import committee_sports
from core.people.role_rules import requirements_prefetch, warnings_for
from core.roles import Cap


def decides_on(staff):
    """``role -> bool``: whether the holder of ``staff`` may see a warning of the role."""
    organizer = Cap.TOURNAMENT_VOLUNTEERS_MANAGE in staff.caps()
    sports = committee_sports(staff)
    return lambda role: organizer or role.decided_by_sport in sports


@dataclass
class Shortfall:
    """One approved person and the roles whose requirements they do not meet."""

    person: Person
    roles: list[Role] = field(default_factory=list)
    #: The warnings of ``roles`` (``core.people.role_rules.warnings_for``).
    texts: list[str] = field(default_factory=list)
    #: The same warnings in English, for a key that is the same in every language.
    keys: list[str] = field(default_factory=list)
    #: When they were given the first of ``roles``.
    since: datetime | None = None

    @property
    def text(self) -> str:
        return " ".join(self.texts)


class RoleShortfalls:
    """The tournament's shortfalls ``staff`` may see, read once when first asked for."""

    def __init__(self, tournament, staff):
        self.tournament = tournament
        self.staff = staff

    @cached_property
    def by_person(self) -> dict[int, Shortfall]:
        """``{person id: Shortfall}``."""
        if Cap.VOLUNTEERS_MANAGE not in self.staff.caps():
            return {}
        decides = decides_on(self.staff)
        roles = Role.objects.select_related("league").prefetch_related(requirements_prefetch())
        people = (
            self.tournament.people.filter(
                status=Person.Status.APPROVED, assignments__role__requirements__isnull=False
            )
            .distinct()
            .prefetch_related(
                "qualification_values",
                Prefetch(
                    "assignments",
                    RoleAssignment.objects.prefetch_related(Prefetch("role", roles)),
                ),
            )
        )
        found = {}
        for person in people:
            short = Shortfall(person)
            for assignment in person.assignments.all():
                role = assignment.role
                if decides(role) and (texts := warnings_for(person, role, given_only=True)):
                    short.roles.append(role)
                    short.texts += texts
                    with override("en"):
                        short.keys += warnings_for(person, role, given_only=True)
                    short.since = min(short.since or assignment.created_at, assignment.created_at)
            if short.texts:
                found[person.pk] = short
        return found

    @cached_property
    def by_user(self) -> dict[int, str]:
        """``{user id: text}`` of those with an account."""
        return {
            short.person.user_id: short.text
            for short in self.by_person.values()
            if short.person.user_id
        }

    @cached_property
    def by_referee(self) -> dict[int, str]:
        """``{referee id: text}`` of those who referee."""
        from soccer.models import Referee

        if not self.by_person:
            return {}
        rows = Referee.objects.filter(person__in=self.by_person).values_list("pk", "person_id")
        return {pk: self.by_person[person_id].text for pk, person_id in rows}

    @cached_property
    def by_seat(self) -> dict[str, str]:
        """``{SeatPerson.key: text}``, for the calendar (``core.people.seats.SeatPerson``)."""
        return {
            **{f"user:{pk}": text for pk, text in self.by_user.items()},
            **{f"referee:{pk}": text for pk, text in self.by_referee.items()},
        }

    def of(self, who) -> str:
        """The text for a ``Person``, a ``Referee`` or a ``User``; ``""`` when there is none."""
        if isinstance(who, Person):
            short = self.by_person.get(who.pk)
        elif (person_id := getattr(who, "person_id", None)) is not None:  # a Referee
            short = self.by_person.get(person_id)
        else:
            return self.by_user.get(getattr(who, "pk", None), "")
        return short.text if short else ""
