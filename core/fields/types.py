"""Field types (LF-01, TP-10, TP-11): the rows, the lookups and the one delete rule.

A type belongs to a group: soccer fields or rescue fields (rooms and other locations have no
type). A tournament starts with Soccer 1v1, Soccer 2v2, Line and Maze (``ensure``: when it is
created, in the migrations for existing ones, and wherever the types are written). These four
are built in (``BUILT_IN``): never renamed or deleted. The organizers add, rename and delete
their own types under Fields; a field or league points to its type by the type's ``code``.
"Other" is the built-in soccer catch-all and has no row. The standard league list
(``core.league_catalog``) stays in the code and names a type by code; ``ensure_code`` puts a
missing standard type back when a catalog league needs it.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils.text import slugify

from core.activity.audit import seed_context
from core.concurrency import snapshot_token
from core.models import OTHER_TABLE_TYPE, Field, FieldType, League, Tournament

SOCCER = FieldType.Group.SOCCER
RESCUE = FieldType.Group.RESCUE

#: The types a tournament starts with: code, name, group. The soccer codes are the ones the
#: scheduler's and the catalog's rules name (1v1, 2v2); the rescue codes match the rescue stage
#: types (line, maze).
SEED = (
    ("1v1", "Soccer 1v1", SOCCER),
    ("2v2", "Soccer 2v2", SOCCER),
    ("line", "Line", RESCUE),
    ("maze", "Maze", RESCUE),
)
OTHER_LABEL = "Other"
#: The seeded types: built in, so their name stays and they are never deleted.
BUILT_IN = frozenset(code for code, _name, _group in SEED)


class FieldTypeError(Exception):
    """A change that cannot be made; the message is shown to the organizer."""


def _seed_row(tournament, code: str) -> FieldType:
    for order, (seed_code, name, group) in enumerate(SEED):
        if seed_code == code:
            return FieldType(
                tournament=tournament, code=code, name=name, group=group, order=order * 10
            )
    raise KeyError(code)


def ensure(tournament) -> None:
    """Give the tournament its seeded types when it has none; never touches existing rows.
    A write: a tournament's creation and the POST paths that change types call it. Each row is
    saved on its own, so each reaches the audit log, marked as a seed (``source: system``)."""
    if FieldType.objects.filter(tournament=tournament).exists():
        return
    with transaction.atomic(), seed_context("field_types"):
        for code, _name, _group in SEED:
            row = _seed_row(tournament, code)
            FieldType.objects.get_or_create(
                tournament=tournament,
                code=code,
                defaults={"name": row.name, "group": row.group, "order": row.order},
            )


def ensure_code(tournament, code: str) -> None:
    """Make sure the seeded type ``code`` has a row (a catalog league or a new field names it).
    A type that is not a seed is not created here."""
    if code not in {c for c, _n, _g in SEED}:
        return
    if not FieldType.objects.filter(tournament=tournament, code=code).exists():
        with seed_context("field_types"):
            _seed_row(tournament, code).save()


def types_of(tournament, group: str | None = None) -> list[FieldType]:
    """The tournament's types (of ``group``, when given). Reading never writes: a tournament with
    no stored rows (one made outside the app) is shown the seed as unsaved rows, which
    ``ensure`` stores."""
    rows = list(FieldType.objects.filter(tournament=tournament))
    if not rows:
        rows = [_seed_row(tournament, code) for code, _n, _g in SEED]
    return [r for r in rows if group is None or r.group == group]


def edit_token(tournament) -> str:
    """Snapshot what the Field types page shows and saves. By code, so that the seed shown
    before it is stored counts as the rows ``ensure`` then stores."""
    return snapshot_token(tournament, [(t.code, t.name) for t in types_of(tournament)])


def label_map(tournament_or_id) -> dict[str, str]:
    """``{code: name}`` for the types, with "Other" always there."""
    tid = getattr(tournament_or_id, "pk", tournament_or_id)
    rows = list(FieldType.objects.filter(tournament_id=tid).values_list("code", "name"))
    labels = dict(rows) if rows else {code: name for code, name, _g in SEED}
    labels.setdefault(OTHER_TABLE_TYPE, OTHER_LABEL)
    return labels


def choices(tournament, group: str = SOCCER) -> list[tuple[str, str]]:
    """``[(code, name)]`` for a select of a ``group`` field: its types in order, then Other for
    soccer."""
    out = [(t.code, t.name) for t in types_of(tournament, group)]
    if group == SOCCER:
        out.append((OTHER_TABLE_TYPE, OTHER_LABEL))
    return out


def default_for(league) -> str:
    """The type a new field opened from ``league``'s page starts with: the league's own type,
    for a rescue league the type of its discipline (Maze for the maze leagues, else Line)."""
    if league.league_type == League.Type.RESCUE:
        config = getattr(league, "rescue_config", None)
        subleague = getattr(config, "subleague", "") or ""
        return "maze" if subleague.startswith("maze") else "line"
    return league.table_type or OTHER_TABLE_TYPE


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
            parts.append(f"{self.fields} field{'s' if self.fields != 1 else ''}")
        if self.leagues:
            parts.append(f"{self.leagues} league{'s' if self.leagues != 1 else ''}")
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
    name = (name or "").strip()
    if not name:
        raise FieldTypeError("A field type needs a name.")
    if name.casefold() == OTHER_LABEL.casefold():
        raise FieldTypeError('"Other" is always there; choose another name.')
    taken = FieldType.objects.filter(tournament=tournament)
    if exclude is not None:
        taken = taken.exclude(pk=exclude.pk)
    if any(
        existing.casefold() == name.casefold() for existing in taken.values_list("name", flat=True)
    ):
        raise FieldTypeError(f'There is already a field type "{name}".')
    return name


def add_type(tournament, name: str, group: str = SOCCER) -> FieldType:
    ensure(tournament)
    if group not in FieldType.Group.values:
        raise FieldTypeError("Choose soccer or rescue for the new field type.")
    name = _clean_name(tournament, name)
    base = (slugify(name) or "type")[:18]
    code, n = base, 1
    taken = set(FieldType.objects.filter(tournament=tournament).values_list("code", flat=True))
    while code in taken or code == OTHER_TABLE_TYPE:
        n += 1
        code = f"{base}-{n}"
    order = (
        max((t.order for t in FieldType.objects.filter(tournament=tournament)), default=-10) + 10
    )
    return FieldType.objects.create(
        tournament=tournament, code=code, name=name, group=group, order=order
    )


def rename_type(row: FieldType, name: str) -> bool:
    if row.code in BUILT_IN:
        if name.strip() != row.name:
            raise FieldTypeError(f"{row.name} is built in; its name stays.")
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
        raise FieldTypeError(f"{row.name} is built in and cannot be deleted.")
    use = use_of(row)
    targets = dict(move_targets(row))
    if use and not targets:
        raise FieldTypeError(
            f"{use.sentence()} use this type. Add another {row.get_group_display().lower()} "
            "field type first, so they have a type to move to."
        )
    if use and not move_to:
        raise FieldTypeError(f"{use.sentence()} use this type. Choose where they go.")
    if move_to == row.code:
        raise FieldTypeError("Choose another type to move them to.")
    if move_to and move_to not in targets:
        raise FieldTypeError("That field type does not exist.")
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


@receiver(post_save, sender=Tournament, dispatch_uid="core.fields.types.seed")
def _seed_new_tournament(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        ensure(instance)
