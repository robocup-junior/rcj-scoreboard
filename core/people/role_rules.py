"""Role rules: a minimum age and a minimum English level per role.

A rule never blocks. :func:`warnings_for` returns the sentences to show beside an assignment
(an approval, an inline assign) when the person falls short or the data for the check is
missing. An empty list means nothing to show.
"""

from core.people.models import EnglishLevel


def _english_rank(level: str) -> int:
    """Position of an English level in :class:`EnglishLevel` order (none lowest)."""
    return EnglishLevel.values.index(level)


def warnings_for(person, role) -> list[str]:
    """The warnings for giving ``role`` to ``person``: age first, then English."""
    found = []
    if role.min_age is not None:
        if person.age is None:
            found.append(
                f"{role.label} asks for at least {role.min_age} years old; the age is not given."
            )
        elif person.age < role.min_age:
            found.append(
                f"{role.label} asks for at least {role.min_age} years old; "
                f"this person is {person.age}."
            )
    if role.min_english:
        required = EnglishLevel(role.min_english).label
        if not person.english_proficiency:
            found.append(
                f"{role.label} asks for {required} English or better; "
                "the English level is not given."
            )
        elif _english_rank(person.english_proficiency) < _english_rank(role.min_english):
            found.append(
                f"{role.label} asks for {required} English or better; this person's English is "
                f"{EnglishLevel(person.english_proficiency).label}."
            )
    return found


def role_warnings(person, roles) -> list[str]:
    """:func:`warnings_for` over several roles, in the order given."""
    return [text for role in roles for text in warnings_for(person, role)]
