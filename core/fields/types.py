"""Field types (LF-01, TP-10, TP-11): the rows, the lookups and the one delete rule.

A tournament starts with the types 1v1 and 2v2 (``ensure``: when it is created, in the migration
for existing ones, and wherever the types are written). The organizers rename, add and delete
types under Fields; a field or league points to its type by the type's ``code``. "Other" is the
built-in catch-all and has no row. The standard league list (``core.league_catalog``) stays in
the code and names a type by code; ``ensure_code`` puts a deleted standard type back when a
catalog league needs it.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils.text import slugify

from core.activity.audit import seed_context
from core.models import OTHER_TABLE_TYPE, Field, FieldType, League, Tournament

#: The types a tournament starts with: code, name.
SEED = (("1v1", "1v1"), ("2v2", "2v2"))
OTHER_LABEL = "Other"


class FieldTypeError(Exception):
    """A change that cannot be made; the message is shown to the organizer."""


def ensure(tournament) -> None:
    """Give the tournament its seeded types when it has none; never touches existing rows.
    A write: a tournament's creation and the POST paths that change types call it. Each row is
    saved on its own, so each reaches the audit log, marked as a seed (``source: system``)."""
    if FieldType.objects.filter(tournament=tournament).exists():
        return
    with transaction.atomic(), seed_context("field_types"):
        for order, (code, name) in enumerate(SEED):
            FieldType.objects.get_or_create(
                tournament=tournament, code=code, defaults={"name": name, "order": order * 10}
            )


def ensure_code(tournament, code: str) -> None:
    """Make sure the seeded type ``code`` has a row (a catalog league names it). A type that is
    not a seed is not created here."""
    names = dict(SEED)
    if code in names and not FieldType.objects.filter(tournament=tournament, code=code).exists():
        with seed_context("field_types"):
            FieldType.objects.create(
                tournament=tournament,
                code=code,
                name=names[code],
                order=list(names).index(code) * 10,
            )


def types_of(tournament) -> list[FieldType]:
    """The tournament's types. Reading never writes: a tournament with no stored rows (one made
    outside the app) is shown the seed as unsaved rows, which ``ensure`` stores."""
    rows = list(FieldType.objects.filter(tournament=tournament))
    if not rows:
        rows = [
            FieldType(tournament=tournament, code=code, name=name, order=i * 10)
            for i, (code, name) in enumerate(SEED)
        ]
    return rows


def label_map(tournament_or_id) -> dict[str, str]:
    """``{code: name}`` for the types, with "Other" always there."""
    tid = getattr(tournament_or_id, "pk", tournament_or_id)
    rows = list(FieldType.objects.filter(tournament_id=tid).values_list("code", "name"))
    labels = dict(rows) if rows else dict(SEED)
    labels.setdefault(OTHER_TABLE_TYPE, OTHER_LABEL)
    return labels


def choices(tournament, *, other: bool = True) -> list[tuple[str, str]]:
    """``[(code, name)]`` for a select: the types in order, then Other."""
    out = [(t.code, t.name) for t in types_of(tournament)]
    if other:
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
            parts.append(f"{self.fields} field{'s' if self.fields != 1 else ''}")
        if self.leagues:
            parts.append(f"{self.leagues} league{'s' if self.leagues != 1 else ''}")
        return " and ".join(parts)


def use_of(row: FieldType) -> Use:
    return Use(
        fields=Field.objects.filter(tournament_id=row.tournament_id, table_type=row.code).count(),
        leagues=League.objects.filter(tournament_id=row.tournament_id, table_type=row.code).count(),
    )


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


def add_type(tournament, name: str) -> FieldType:
    ensure(tournament)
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
    return FieldType.objects.create(tournament=tournament, code=code, name=name, order=order)


def rename_type(row: FieldType, name: str) -> bool:
    name = _clean_name(row.tournament, name, exclude=row)
    if name == row.name:
        return False
    row.name = name
    row.save(update_fields=["name"])
    return True


def delete_type(row: FieldType, *, move_to: str | None = None) -> int:
    """Delete ``row``. Fields and leagues of this type move to ``move_to`` (another type's code,
    or "other"); in use without a place to move to is refused. Returns the rows moved. Each
    moved row is saved on its own (audit)."""
    use = use_of(row)
    if use and not move_to:
        raise FieldTypeError(f"{use.sentence()} use this type. Choose where they go.")
    if move_to == row.code:
        raise FieldTypeError("Choose another type to move them to.")
    if (
        move_to
        and move_to != OTHER_TABLE_TYPE
        and not FieldType.objects.filter(tournament_id=row.tournament_id, code=move_to).exists()
    ):
        raise FieldTypeError("That field type does not exist.")
    moved = 0
    with transaction.atomic():
        for field in Field.objects.filter(tournament_id=row.tournament_id, table_type=row.code):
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
