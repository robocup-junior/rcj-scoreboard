"""The warnings a save shows for the roles it newly gives people (``core.people.role_rules``)."""

from django.db.models import Q

from core.people.models import Role
from core.people.role_rules import role_warnings
from core.people.role_tokens import assigned_tokens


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
