"""Create soccer tables in numbered batches (#310 W4).

Plain ``Field`` rows with a table type and the leagues of that type, the same as the field form
makes them, numbered on from the highest number in use. The shared "Soccer playing times"
availability profile of the fields plan (#377 C) is not built yet: until it exists, a batch can
be given the leagues' daily hours on every tournament day (``fill_window_availability``), which
is what "Fill availability from time window" does per league.
"""

import datetime
import re

from auditlog.models import LogEntry
from django.core.exceptions import ValidationError

from core.audit import created_changes, log_bulk
from core.models import Field
from soccer.models import FieldAvailability


def next_numbers(tournament, prefix: str, count: int) -> list[int]:
    """The next ``count`` free numbers for names like ``"<prefix> 7"``, above the highest in use."""
    pattern = re.compile(rf"^{re.escape(prefix)} (\d+)$")
    used = [
        int(m.group(1))
        for name in tournament.fields.values_list("name", flat=True)
        if (m := pattern.match(name))
    ]
    start = max(used, default=0) + 1
    return list(range(start, start + count))


def short_prefix(prefix: str) -> str:
    return (prefix.strip()[:1] or "T").upper()


def create_table_batch(
    tournament, *, count: int, table_type: str, prefix: str, leagues
) -> list[Field]:
    """Create ``count`` tables of ``table_type`` for ``leagues``, one row at a time.

    The caller holds the tournament lock inside its transaction.
    """
    leagues = list(leagues)
    tables = []
    for number in next_numbers(tournament, prefix, count):
        table = Field.objects.create(
            tournament=tournament,
            name=f"{prefix} {number}",
            short_name=f"{short_prefix(prefix)}{number}",
            table_type=table_type,
        )
        if leagues:
            table.leagues.set(leagues)
        tables.append(table)
    return tables


def fill_window_availability(tournament, fields, *, actor=None) -> int:
    """Give each of ``fields`` the daily hours of the leagues it serves on every tournament day.

    A field's window runs from the earliest start to the latest end of its leagues' time windows
    (each a league's own, else the tournament's), or is the tournament's own when it lists no
    league. Nothing is made for a field without a window. Returns the windows created.
    """
    days = [
        tournament.start_date + datetime.timedelta(days=n)
        for n in range((tournament.end_date - tournament.start_date).days + 1)
    ]
    created = []
    for field in fields:
        leagues = list(field.leagues.all())
        sources = [lg.time_window() for lg in leagues] if leagues else [tournament.time_window()]
        windows = [w for w in sources if w is not None]
        if not windows:
            continue
        starts_at = min(w.starts_at for w in windows)
        ends_at = max(w.ends_at for w in windows)
        taken = set(field.availability.values_list("date", flat=True))
        created += FieldAvailability.objects.bulk_create(
            FieldAvailability(field=field, date=day, starts_at=starts_at, ends_at=ends_at)
            for day in days
            if day not in taken
        )
    log_bulk(created, action=LogEntry.Action.CREATE, actor=actor, changes_for=created_changes)
    return len(created)


# -- the names editor (wizard step "Fields and tables", and the tournament Fields page) ----------

DEFAULT_PREFIX = "Table"
MAX_BULK = 60


class NamesError(Exception):
    """Host-facing refusal; nothing was saved."""


def derive_short_name(name: str) -> str:
    """ "Table 12" -> "T12": the first letter and every digit (a short name must hold a number)."""
    digits = "".join(re.findall(r"\d+", name))
    initial = next((c for c in name if c.isalpha()), "")
    return f"{initial.upper()}{digits}"[:20] or digits[:20]


def existing_prefix(tournament) -> str:
    """The prefix to prefill when generating more: the most used "<prefix> <number>" among the
    tournament's fields, else "Table"."""
    counts: dict[str, int] = {}
    for name in tournament.fields.values_list("name", flat=True):
        if m := re.match(r"^(.*\S)\s+\d+$", name):
            counts[m.group(1)] = counts.get(m.group(1), 0) + 1
    return max(counts, key=lambda p: (counts[p], p), default=DEFAULT_PREFIX)


def numbered_names(tournament, prefix: str, count: int, *, pending=()) -> list[str]:
    """``count`` names "<prefix> N", numbered on from the highest number in use (saved or in
    ``pending``, the unsaved draft rows), so neither a re-run nor a second click duplicates."""
    pattern = re.compile(rf"^{re.escape(prefix)} (\d+)$")
    used = [
        int(m.group(1))
        for name in [*tournament.fields.values_list("name", flat=True), *pending]
        if (m := pattern.match(name.strip()))
    ]
    start = max(used, default=0) + 1
    return [f"{prefix} {n}" for n in range(start, start + count)]


def save_names(
    tournament,
    *,
    renames: dict[int, str],
    new_names: list[str],
    leagues=(),
    allowed=None,
    new_leagues=None,
):
    """Rename existing fields and create the new ones, all or nothing.

    ``renames`` maps a field id to its (possibly unchanged) name; ``allowed`` limits which ids
    may change (None: any). A blank new name is ignored; a blank existing name is an error.
    Raises ``NamesError`` for a name without a number, a repeat, or a too long name. New fields
    are "any league" when ``leagues`` is empty; ``new_leagues`` (one list of leagues per entry
    of ``new_names``) gives each new field its own. Returns ``(renamed, created)``. The caller holds
    the tournament lock in its transaction.
    """
    fields = {f.pk: f for f in tournament.fields.all()}
    final: dict[str, int | None] = {}  # lower-cased name -> field id (None: a new one)
    changed: list[Field] = []
    for pk, field in fields.items():
        name = (
            renames.get(pk, field.name).strip()
            if (allowed is None or pk in allowed)
            else field.name
        )
        if not name:
            raise NamesError(f"The name of {field.name} cannot be empty. Delete the field instead.")
        if name != field.name:
            changed.append(field)
            field.name = name
        _claim(final, name, pk)
    created = []
    own_leagues = new_leagues if new_leagues is not None else [leagues] * len(new_names)
    for raw, serves in zip(new_names, own_leagues, strict=True):
        name = " ".join(raw.split())
        if name:
            _claim(final, name, None)
            created.append((name, list(serves)))
    for field in changed:
        _check(field.name, field.short_name)
    for name, _serves in created:
        _check(name, derive_short_name(name))
    renamed = []
    for field in changed:
        # Through save(), so each rename reaches the audit log.
        field.save(update_fields=["name"])
        renamed.append(field)
    made = []
    for name, serves in created:
        extra = {}
        # A new field takes its table type from the league it is made for, as the field form
        # does; with no league, or leagues of different types, it stays "other".
        types = {lg.table_type for lg in serves if lg.table_type}
        if len(types) == 1:
            extra["table_type"] = types.pop()
        field = Field.objects.create(
            tournament=tournament, name=name, short_name=derive_short_name(name), **extra
        )
        if serves:
            field.leagues.set(serves)
        made.append(field)
    return renamed, made


def _claim(final: dict, name: str, pk) -> None:
    key = name.casefold()
    if key in final:
        raise NamesError(f"The name {name!r} is used twice. Names must be different.")
    final[key] = pk


def _check(name: str, short_name: str) -> None:
    probe = Field(name=name, short_name=short_name)
    try:
        probe.clean_fields(exclude=["tournament"])
    except ValidationError as exc:
        text = "; ".join(m for msgs in exc.message_dict.values() for m in msgs)
        raise NamesError(f"{name!r}: {text}") from exc
