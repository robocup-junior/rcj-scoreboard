"""Field types: the rows, the lookups and the one delete rule.

A type belongs to a group: soccer fields or rescue fields (rooms and other locations have no
type). A field or league points to its type by the type's ``code``. The seeded types are built in:
never renamed or deleted. "Other" is the built-in soccer catch-all and has no row. The standard
league list (``core.league_catalog``) stays in the code and names a type by code; ``ensure_code``
puts a missing standard type back when a catalog league needs it.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from django.db import transaction

from core.activity.audit import seed_context
from core.models import OTHER_TABLE_TYPE, Field, FieldType, League
from core.seeded import ListError, SeededList
from core.text import counted

SOCCER = FieldType.Group.SOCCER
RESCUE = FieldType.Group.RESCUE

#: The soccer codes are the ones the scheduler's and the catalog's rules name (1v1, 2v2); the
#: rescue codes match the rescue stage types (line, maze).
SEED = (
    FieldType(code="1v1", name="Soccer 1v1", group=SOCCER),
    FieldType(code="2v2", name="Soccer 2v2", group=SOCCER),
    FieldType(code="line", name="Line", group=RESCUE),
    FieldType(code="maze", name="Maze", group=RESCUE),
)
OTHER_LABEL = "Other"
BUILT_IN = frozenset(row.code for row in SEED)
TYPES = SeededList(
    SEED,
    no_name="A field type needs a name.",
    taken='There is already a field type "{}".',
    key="code",
    separator="-",
    reserved=frozenset({OTHER_TABLE_TYPE}),
)


def ensure_code(tournament, code: str) -> None:
    """Make sure the seeded type ``code`` has a row (a catalog league or a new field names it).
    A type that is not a seed is not created here."""
    if code in BUILT_IN and not FieldType.objects.filter(tournament=tournament, code=code).exists():
        with seed_context("field_types"):
            next(row for row in TYPES.seed_rows(tournament) if row.code == code).save()


def types_of(tournament, group: str | None = None) -> list[FieldType]:
    """The tournament's types (of ``group``, when given)."""
    return [r for r in TYPES.rows(tournament) if group is None or r.group == group]


def label_map(tournament) -> dict[str, str]:
    """``{code: name}`` for the types of the tournament (or its pk), with "Other" always there."""
    return {OTHER_TABLE_TYPE: OTHER_LABEL, **TYPES.names(tournament)}


def choices(tournament, group: str = SOCCER) -> list[tuple[str, str]]:
    """``[(code, name)]`` for a select of a ``group`` field: its types in order, then Other for
    soccer."""
    out = [(t.code, t.name) for t in types_of(tournament, group)]
    if group == SOCCER:
        out.append((OTHER_TABLE_TYPE, OTHER_LABEL))
    return out


def label_for(field) -> str:
    """The type name shown for ``field`` (a code no row has shows as the code itself)."""
    labels = getattr(field, "_field_type_labels", None)
    if labels is None:
        labels = field._field_type_labels = label_map(field.tournament_id)
    return labels.get(field.table_type, field.table_type)


def attach_labels(fields) -> list:
    """Read each tournament's type names once for a list of fields (one query, not one per
    field). Returns the list."""
    fields = list(fields)
    maps: dict[int, dict[str, str]] = {}
    for f in fields:
        if f.tournament_id not in maps:
            maps[f.tournament_id] = label_map(f.tournament_id)
        f._field_type_labels = maps[f.tournament_id]
    return fields


@dataclass(frozen=True)
class Use:
    fields: int
    leagues: int

    @property
    def total(self) -> int:
        return self.fields + self.leagues

    def __bool__(self) -> bool:
        return bool(self.total)

    def sentence(self) -> str:
        parts = []
        if self.fields:
            parts.append(counted(self.fields, "field"))
        if self.leagues:
            parts.append(counted(self.leagues, "league"))
        return " and ".join(parts)


def use_of(row: FieldType) -> Use:
    return Use(
        fields=Field.objects.filter(
            tournament_id=row.tournament_id, group=row.group, table_type=row.code
        ).count(),
        leagues=League.objects.filter(tournament_id=row.tournament_id, table_type=row.code).count(),
    )


def uses_of(tournament) -> dict[tuple[str, str], Use]:
    """``{(group, code): Use}`` for every type, for the whole list at once."""

    def counts(rows, *key):
        return Counter(rows.filter(tournament=tournament).values_list(*key))

    fields = counts(Field.objects, "group", "table_type")
    leagues = counts(League.objects, "table_type")
    return {
        (t.group, t.code): Use(fields[t.group, t.code], leagues[t.code,])
        for t in types_of(tournament)
    }


def _clean_name(tournament, name: str, *, exclude=None) -> str:
    if (name or "").strip().casefold() == OTHER_LABEL.casefold():
        raise ListError('"Other" is always there; choose another name.')
    return TYPES.clean_name(tournament, name, exclude=exclude)


def add_type(tournament, name: str, group: str = SOCCER) -> FieldType:
    TYPES.ensure(tournament)
    if group not in FieldType.Group.values:
        raise ListError("Choose soccer or rescue for the new field type.")
    row = FieldType(tournament=tournament, name=_clean_name(tournament, name), group=group)
    TYPES.place(row)
    row.save()
    return row


def rename_type(row: FieldType, name: str) -> bool:
    if row.code in BUILT_IN:
        if name.strip() != row.name:
            raise ListError(f"{row.name} is built in; its name stays.")
        return False
    name = _clean_name(row.tournament, name, exclude=row)
    if name == row.name:
        return False
    row.name = name
    row.save(update_fields=["name"])
    return True


def move_targets(row: FieldType) -> list[tuple[str, str]]:
    """Where the fields and leagues of ``row`` may go when it is deleted: the other types of its
    group (and Other for soccer)."""
    return [(c, n) for c, n in choices(row.tournament, row.group) if c != row.code]


def delete_type(row: FieldType, *, move_to: str | None = None) -> int:
    """Delete ``row``. Fields and leagues of this type move to ``move_to`` (another type of the
    same group, or "other" for soccer); in use without a place to move to is refused. Returns the
    rows moved. Each moved row is saved on its own (audit)."""
    if row.code in BUILT_IN:
        raise ListError(f"{row.name} is built in and cannot be deleted.")
    use = use_of(row)
    targets = dict(move_targets(row))
    if use and not targets:
        raise ListError(
            f"{use.sentence()} use this type. Add another {row.get_group_display().lower()} "
            "field type first, so they have a type to move to."
        )
    if use and not move_to:
        raise ListError(f"{use.sentence()} use this type. Choose where they go.")
    if move_to == row.code:
        raise ListError("Choose another type to move them to.")
    if move_to and move_to not in targets:
        raise ListError("That field type does not exist.")
    moved = 0
    with transaction.atomic():
        for field in Field.objects.filter(
            tournament_id=row.tournament_id, group=row.group, table_type=row.code
        ):
            field.table_type = move_to
            field.save(update_fields=["table_type"])
            moved += 1
        for league in League.objects.filter(tournament_id=row.tournament_id, table_type=row.code):
            # A league's type is optional: "Other" means none.
            league.table_type = "" if move_to == OTHER_TABLE_TYPE else move_to
            league.save(update_fields=["table_type"])
            moved += 1
        row.delete()
    return moved
