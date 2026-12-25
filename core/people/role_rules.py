"""Role requirements: what a role asks for, checked against a person's qualifications.

A requirement never blocks. :func:`warnings_for` returns the sentences to show beside an
assignment (an approval, an inline assign) when the person falls short or the value for the
check is missing. An empty list means nothing to show. Blocking was left out on purpose:
people often gain a qualification later, and the committee or organizer giving the role
decides with the warning in front of them.

:func:`value_of` is the one place a person's value is read: a built-in qualification reads the
person's own field, a custom one its :class:`~core.people.qualifications.PersonQualification`.
"""

from django.db.models import Prefetch, Q, prefetch_related_objects

from core.people.models import EnglishLevel, Role
from core.people.qualifications import YES, Qualification, RoleRequirement
from core.people.role_tokens import assigned_tokens


def _custom_values(person) -> dict[int, str]:
    """``{qualification id: value}`` for ``person``, read once per instance (a prefetch of
    ``qualification_values`` is used when there is one)."""
    try:
        return person._qualification_values
    except AttributeError:
        values = {row.qualification_id: row.value for row in person.qualification_values.all()}
        person._qualification_values = values
        return values


def value_of(qualification: Qualification, person) -> str:
    """``person``'s value of ``qualification`` as text; ``""`` when not given."""
    field = qualification.person_field
    if field == Qualification.PersonField.AGE:
        return "" if person.age is None else str(person.age)
    if field == Qualification.PersonField.ENGLISH:
        level = person.english_proficiency
        return EnglishLevel(level).label if level else ""
    return _custom_values(person).get(qualification.pk, "")


def _number(text: str) -> int | None:
    try:
        return int(text)
    except ValueError:
        return None


def _level(qualification: Qualification, text: str) -> int | None:
    try:
        return qualification.levels.index(text)
    except ValueError:
        return None


def shortfall(requirement: RoleRequirement, person, *, given_only=False) -> str | None:
    """Why ``person`` does not meet ``requirement``, or ``None`` when they do.

    ``given_only``: only for a value the person gave that is too low, not for a missing one. A
    yes/no qualification stores only a yes, so its missing one never counts then."""
    q, role, minimum = requirement.qualification, requirement.role, requirement.minimum
    have = value_of(q, person)
    if q.kind == Qualification.Kind.YES_NO:
        if have == YES or given_only:
            return None
        return f"{role.label} asks for {q.name}; this person has not said they have it."
    if q.kind == Qualification.Kind.NUMBER:
        asked, held, wording = _number(minimum), _number(have), f"{minimum} or more"
    else:
        asked, held, wording = _level(q, minimum), _level(q, have), f"{minimum} or better"
    if asked is None:  # a minimum no longer valid asks for nothing
        return None
    if held is None:
        if given_only:
            return None
        return f"{role.label} asks for {q.name} {wording}; {q.name} is not given."
    if held < asked:
        return f"{role.label} asks for {q.name} {wording}; this person has {have}."
    return None


def warnings_for(person, role, *, given_only=False) -> list[str]:
    """The warnings for ``person`` in ``role``, in the qualifications' order (``given_only``:
    :func:`shortfall`)."""
    found = []
    for requirement in role.requirements.all():
        requirement.role = role  # the label without a query per row
        if text := shortfall(requirement, person, given_only=given_only):
            found.append(text)
    return found


def requirements_prefetch() -> Prefetch:
    """``role.requirements`` with their qualifications, for ``prefetch_related``."""
    return Prefetch("requirements", RoleRequirement.objects.select_related("qualification"))


def prefetch_requirements(roles) -> None:
    """Load each role's requirements with their qualifications in two queries (a no-op for
    roles that have them already)."""
    prefetch_related_objects(list(roles), requirements_prefetch())


def role_warnings(person, roles) -> list[str]:
    """:func:`warnings_for` over several roles, in the order given."""
    roles = list(roles)
    prefetch_requirements(roles)
    return [text for role in roles for text in warnings_for(person, role)]


def gained_warnings(tournament, people, held) -> list[str]:
    """Warnings for the roles each of ``people`` now holds and did not hold before the save, each
    starting with the person's name: they show on a list, away from the person.

    ``held`` maps each person's pk to the tokens it held then (``assigned_tokens``): a built-in
    role's permission key, or the role's pk for a custom or referee role."""
    after = assigned_tokens(people)
    gained = {person.pk: after[person.pk] - held[person.pk] for person in people}
    if not any(gained.values()):
        return []
    pks = {int(token) for tokens in gained.values() for token in tokens if token.isdigit()}
    keys = {token for tokens in gained.values() for token in tokens if not token.isdigit()}
    roles = list(
        Role.objects.filter(tournament=tournament).filter(Q(pk__in=pks) | Q(permission__in=keys))
    )
    notes = []
    for person in people:
        own = [role for role in roles if (role.permission or str(role.pk)) in gained[person.pk]]
        notes += [f"{person.full_name}: {text}" for text in role_warnings(person, own)]
    return notes
