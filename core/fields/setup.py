"""Add numbered fields and rooms in one go ("+ Add fields" on the Fields & rooms page).

Plain ``Field`` rows of one group and type for the chosen leagues, the same as the field form
makes them, numbered on from the highest number in use. A new field has no hours of its own: it
follows the hours of its leagues until someone paints them on the calendar (``core.calendar.hours``).
"""

import re

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

from core.fields import types as field_types
from core.models import Field

DEFAULT_PREFIX = "Field"  # not translated
MAX_BULK = 60


class NamesError(Exception):
    """Host-facing refusal; nothing was saved."""


def derive_short_name(name: str) -> str:
    """ "Field 12" -> "F12": the first letter and every digit (a short name must hold a number)."""
    digits = "".join(re.findall(r"\d+", name))
    initial = next((c for c in name if c.isalpha()), "")
    return f"{initial.upper()}{digits}"[:20] or digits[:20]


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
    prefix: str,
    count: int,
    table_type: str,
    leagues,
    group=Field.Group.SOCCER,
    is_test: bool = False,
    feature_table: bool = False,
    exact: bool = False,
) -> list[Field]:
    """Create ``count`` locations "<prefix> N" of ``group`` and ``table_type`` for ``leagues``
    (none: any league of the group), numbered on from the highest number in use, each a test
    or feature field when asked. ``exact`` (a room set up from a calendar item): the one
    location ``prefix`` as typed, no number. Raises ``NamesError`` for a name that is not
    valid. The caller holds the tournament lock in its transaction."""
    if exact and count != 1:
        raise NamesError(_("Only one location is set up at a time from a calendar item."))
    leagues = list(leagues)
    made = []
    field_types.ensure_code(tournament, table_type)
    for name in [prefix] if exact else numbered_names(tournament, prefix, count):
        short = Field.free_short_name(tournament.pk, name) if exact else derive_short_name(name)
        _check(name, short, group)
        # Names differ by more than case, as on a rename ("field 1" and "Field 1" are one place).
        # A room set up from a calendar item also by more than spacing: an import keeps a name
        # like "Room  B" as it came. The error names the location stored.
        taken = (
            _same_name(tournament, name)
            if exact
            else (name if tournament.fields.filter(name__iexact=name).exists() else None)
        )
        if taken is not None:
            text = (
                _("%(name)s is already in use; pick another name.")
                if exact
                else _("%(name)s is already in use; pick another name start.")
            )
            raise NamesError(text % {"name": repr(taken)})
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
    return made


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
        text = "; ".join(m for msgs in exc.message_dict.values() for m in msgs)
        raise NamesError(f"{name!r}: {text}") from exc
