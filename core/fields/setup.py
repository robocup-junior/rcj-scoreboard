"""Add numbered fields and rooms in one go ("+ Add fields" on the Fields & rooms page).

Plain ``Field`` rows of one group and type for the chosen leagues, the same as the field form
makes them, numbered on from the highest number in use. A new field has no hours of its own: it
follows the hours of its leagues until someone paints them on the calendar (``core.calendar.hours``).
"""

import re

from django.core.exceptions import ValidationError

from core.fields import types as field_types
from core.models import Field

DEFAULT_PREFIX = "Field"
MAX_BULK = 60


class NamesError(Exception):
    """Host-facing refusal; nothing was saved."""


def derive_short_name(name: str) -> str:
    """ "Field 12" -> "F12": the first letter and every digit (a short name must hold a number)."""
    digits = "".join(re.findall(r"\d+", name))
    initial = next((c for c in name if c.isalpha()), "")
    return f"{initial.upper()}{digits}"[:20] or digits[:20]


def full_name_short_name(tournament, name: str) -> str:
    """The short name of a location named in full. A name that fits is its own short name. A
    longer one is cut, and a number that the cut would lose stays at the end ("Hall B Entry
    League Field 12" -> "Hall B Entry Leag 12"): a soccer field's short name must hold one. When
    another location has that short name, a count goes before the number ("… (2) 12")."""
    limit = Field._meta.get_field("short_name").max_length
    numbers = list(re.finditer(r"\d+", name))
    if not numbers or numbers[-1].end() <= limit or len(numbers[-1].group()) > limit // 2:
        return Field.free_short_name(tournament.pk, name)
    number = numbers[-1].group()
    taken = set(tournament.fields.values_list("short_name", flat=True))
    tail, n = f" {number}", 1
    while (short := name[: limit - len(tail)].rstrip() + tail) in taken:
        n += 1
        tail = f" ({n}) {number}"
    return short


def numbered_names(tournament, prefix: str, count: int) -> list[str]:
    """``count`` names "<prefix> N", numbered on from the highest number in use (in any case:
    names differ by more than case), so a re-run never repeats a name. The Add fields page's
    preview (``static/js/locations_add.js``) numbers the same way."""
    pattern = re.compile(rf"^{re.escape(prefix)} (\d+)$", re.IGNORECASE)
    used = [
        int(m.group(1))
        for name in tournament.fields.values_list("name", flat=True)
        if (m := pattern.match(name.strip()))
    ]
    start = max(used, default=0) + 1
    return [f"{prefix} {n}" for n in range(start, start + count)]


def add_fields(
    tournament,
    *,
    prefix: str = "",
    count: int = 0,
    table_type: str,
    leagues,
    group=Field.Group.SOCCER,
    is_test: bool = False,
    feature_table: bool = False,
    names: list[str] | None = None,
) -> list[Field]:
    """Create ``count`` locations "<prefix> N" of ``group`` and ``table_type`` for ``leagues``
    (none: any league of the group), numbered on from the highest number in use, each a test
    or feature field when asked. ``names`` (full names typed on the Add fields page, or the one
    room set up from a calendar item): those locations as typed, no number; ``prefix`` and
    ``count`` are not used. Raises ``NamesError`` for names that are not valid, naming every one
    of ``names`` that is bad; the caller then rolls back. The caller holds the tournament lock in its transaction."""
    exact = names is not None
    leagues = list(leagues)
    made = []
    seen, twice, taken, invalid = set(), [], [], []
    field_types.ensure_code(tournament, table_type)
    for name in names if exact else numbered_names(tournament, prefix, count):
        if exact:
            if name.casefold() in seen:
                twice.append(name)
                continue
            seen.add(name.casefold())
        short = full_name_short_name(tournament, name) if exact else derive_short_name(name)
        try:
            _check(name, short, group)
        except NamesError as exc:
            if not exact:
                raise
            invalid.append(str(exc))
            continue
        # Names differ by more than case, as on a rename ("field 1" and "Field 1" are one place).
        # A name typed in full also by more than spacing: an import keeps a name like "Room  B"
        # as it came. The error names the location stored.
        stored = (
            _same_name(tournament, name)
            if exact
            else (name if tournament.fields.filter(name__iexact=name).exists() else None)
        )
        if stored is not None:
            if not exact:
                raise NamesError(f"“{stored}” is already in use; pick another name start.")
            taken.append(stored)
            continue
        field = Field.objects.create(
            tournament=tournament,
            group=group,
            name=name,
            short_name=short,
            table_type=table_type,
            is_test=is_test,
            feature_table=feature_table,
        )
        if leagues:
            field.leagues.set(leagues)
        made.append(field)
    errors = []
    if twice:
        twice = list(dict.fromkeys(twice))
        errors.append(
            f"“{twice[0]}” is in the list twice."
            if len(twice) == 1
            else f"These names are in the list twice: {quoted(twice)}."
        )
    if len(taken) == 1:
        errors.append(f"“{taken[0]}” is already in use; pick another name.")
    elif taken:
        errors.append(f"These names are already used here: {quoted(taken)}.")
    if errors or invalid:
        raise NamesError(" ".join(errors + invalid))
    return made


def quoted(names) -> str:
    return ", ".join(f"“{name}”" for name in names)


def _same_name(tournament, name: str) -> str | None:
    """The location name of ``tournament`` that is ``name`` but for case and runs of spaces."""
    key = " ".join(name.split()).casefold()
    names = tournament.fields.values_list("name", flat=True)
    return next((n for n in names if " ".join(n.split()).casefold() == key), None)


def _check(name: str, short_name: str, group) -> None:
    probe = Field(name=name, short_name=short_name, group=group)
    try:
        probe.clean_fields(exclude=["tournament"])
        probe.clean()  # the soccer digit rule
    except ValidationError as exc:
        # The short name is made from the name: when the name is refused, that says it all.
        found = exc.message_dict
        text = " ".join(
            m for msgs in ([found["name"]] if "name" in found else found.values()) for m in msgs
        )
        raise NamesError(f"“{name}”: {text}") from exc
