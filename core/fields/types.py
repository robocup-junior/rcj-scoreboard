"""Field types (LF-01, TP-10, TP-11): the rows, the lookups and the one delete rule."""

from __future__ import annotations

from dataclasses import dataclass

from django.db import transaction
from django.db.models import Count
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from core.activity.audit import seed_context
from core.i18n.sentences import joined
from core.models import OTHER_TABLE_TYPE, Field, FieldType, League, Tournament
from core.seeded_vocab import clean_vocab_name, ensure_seeded, unique_slug

SOCCER = FieldType.Group.SOCCER
RESCUE = FieldType.Group.RESCUE

# Stored names.
SEED = (
    ("1v1", "Soccer 1v1", SOCCER),  # not translated
    ("2v2", "Soccer 2v2", SOCCER),  # not translated
    ("line", "Line", RESCUE),  # not translated
    ("maze", "Maze", RESCUE),  # not translated
)
#: The name no type may have, whatever the page's language.
OTHER_LABEL = "Other"  # not translated
BUILT_IN = frozenset(code for code, _name, _group in SEED)


class FieldTypeError(Exception):
    """A change that cannot be made; the message is shown to the organizer."""


def _seed_row(tournament_id: int, code: str) -> FieldType:
    for order, (seed_code, name, group) in enumerate(SEED):
        if seed_code == code:
            return FieldType(
                tournament_id=tournament_id, code=code, name=name, group=group, order=order * 10
            )
    raise KeyError(code)


def seed_rows(tournament_id: int) -> list[FieldType]:
    return [_seed_row(tournament_id, code) for code, _n, _g in SEED]


def ensure(tournament) -> None:
    """Give the tournament its seeded types when it has none; never touches existing rows."""
    ensure_seeded(FieldType, tournament, seed_rows, "field_types")


def ensure_code(tournament, code: str) -> None:
    """Make sure the seeded type ``code`` has a row."""
    if code not in BUILT_IN:
        return
    if not FieldType.objects.filter(tournament=tournament, code=code).exists():
        row = _seed_row(tournament.pk, code)
        with seed_context("field_types"):
            FieldType.objects.get_or_create(
                tournament=tournament,
                code=code,
                defaults={"name": row.name, "group": row.group, "order": row.order},
            )


def types_of(tournament, group: str | None = None) -> list[FieldType]:
    rows = list(FieldType.objects.filter(tournament=tournament)) or seed_rows(tournament.pk)
    return [r for r in rows if group is None or r.group == group]


def label_map(tournament_or_id) -> dict[str, str]:
    """``{code: name}`` for the types, with "Other" always there."""
    tid = getattr(tournament_or_id, "pk", tournament_or_id)
    rows = list(FieldType.objects.filter(tournament_id=tid).values_list("code", "name"))
    labels = dict(rows) if rows else {code: name for code, name, _g in SEED}
    labels.setdefault(OTHER_TABLE_TYPE, _("Other"))
    return labels


def choices(tournament, group: str = SOCCER) -> list[tuple[str, str]]:
    out = [(t.code, t.name) for t in types_of(tournament, group)]
    if group == SOCCER:
        out.append((OTHER_TABLE_TYPE, _("Other")))
    return out


def default_for(league) -> str:
    if league.league_type == League.Type.RESCUE:
        config = getattr(league, "rescue_config", None)
        subleague = getattr(config, "subleague", "") or ""
        return "maze" if subleague.startswith("maze") else "line"
    return league.table_type or OTHER_TABLE_TYPE


def label_for(field) -> str:
    labels = getattr(field, "_field_type_labels", None)
    if labels is None:
        labels = field._field_type_labels = label_map(field.tournament_id)
    return labels.get(field.table_type, field.table_type)


def attach_labels(fields) -> list:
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
            text = ngettext("%(count)s field", "%(count)s fields", self.fields)
            parts.append(text % {"count": self.fields})
        if self.leagues:
            text = ngettext("%(count)s league", "%(count)s leagues", self.leagues)
            parts.append(text % {"count": self.leagues})
        return joined(parts)


def use_of(row: FieldType) -> Use:
    return Use(
        fields=Field.objects.filter(
            tournament_id=row.tournament_id, group=row.group, table_type=row.code
        ).count(),
        leagues=League.objects.filter(tournament_id=row.tournament_id, table_type=row.code).count(),
    )


def usage_by_row(tournament) -> dict[tuple[str, str], Use]:
    """``{(group, code): Use}`` for all field types of ``tournament`` in 2 grouped queries."""
    field_counts = {
        (g, code): n
        for g, code, n in Field.objects.filter(tournament=tournament)
        .values_list("group", "table_type")
        .annotate(n=Count("pk"))
    }
    league_counts = dict(
        League.objects.filter(tournament=tournament)
        .values_list("table_type")
        .annotate(n=Count("pk"))
    )
    keys = set(field_counts) | {(g, code) for g in FieldType.Group.values for code in league_counts}
    return {
        (g, code): Use(fields=field_counts.get((g, code), 0), leagues=league_counts.get(code, 0))
        for g, code in keys
    }


def _clean_name(tournament, name: str, *, exclude=None) -> str:
    return clean_vocab_name(
        name,
        FieldType.objects.filter(tournament=tournament),
        error_cls=FieldTypeError,
        blank_msg=_("A field type needs a name."),
        dup_msg=_('There is already a field type "{name}".'),
        exclude_pk=exclude.pk if exclude is not None else None,
        reserved=tuple(
            (name, _('"Other" is always there; choose another name.'))
            for name in (OTHER_LABEL, _("Other"))
        ),
    )


def add_type(tournament, name: str, group: str = SOCCER) -> FieldType:
    ensure(tournament)
    if group not in FieldType.Group.values:
        raise FieldTypeError(_("Choose soccer or rescue for the new field type."))
    name = _clean_name(tournament, name)
    existing = list(FieldType.objects.filter(tournament=tournament))
    code = unique_slug(
        name,
        {t.code for t in existing},
        max_length=20,
        fallback="type",
        sep="-",
        reserved={OTHER_TABLE_TYPE},
    )
    order = max((t.order for t in existing), default=-10) + 10
    return FieldType.objects.create(
        tournament=tournament, code=code, name=name, group=group, order=order
    )


def rename_type(row: FieldType, name: str) -> bool:
    if row.code in BUILT_IN:
        if name.strip() != row.name:
            raise FieldTypeError(_("%(name)s is built in; its name stays.") % {"name": row.name})
        return False
    name = _clean_name(row.tournament, name, exclude=row)
    if name == row.name:
        return False
    row.name = name
    row.save(update_fields=["name"])
    return True


def move_targets(row: FieldType) -> list[tuple[str, str]]:
    return [(c, n) for c, n in choices(row.tournament, row.group) if c != row.code]


def delete_type(row: FieldType, *, move_to: str | None = None) -> int:
    if row.code in BUILT_IN:
        raise FieldTypeError(_("%(name)s is built in and cannot be deleted.") % {"name": row.name})
    use = use_of(row)
    targets = dict(move_targets(row))
    if use and not targets:
        text = (
            _(
                "%(use)s use this type. Add another soccer field type first, so they have a "
                "type to move to."
            )
            if row.group == SOCCER
            else _(
                "%(use)s use this type. Add another rescue field type first, so they have a "
                "type to move to."
            )
        )
        raise FieldTypeError(text % {"use": use.sentence()})
    if use and not move_to:
        raise FieldTypeError(
            _("%(use)s use this type. Choose where they go.") % {"use": use.sentence()}
        )
    if move_to == row.code:
        raise FieldTypeError(_("Choose another type to move them to."))
    if move_to and move_to not in targets:
        raise FieldTypeError(_("That field type does not exist."))
    moved = 0
    with transaction.atomic():
        for field in Field.objects.filter(
            tournament_id=row.tournament_id, group=row.group, table_type=row.code
        ):
            field.table_type = move_to
            field.save(update_fields=["table_type"])
            moved += 1
        for league in League.objects.filter(tournament_id=row.tournament_id, table_type=row.code):
            league.table_type = "" if move_to == OTHER_TABLE_TYPE else move_to
            league.save(update_fields=["table_type"])
            moved += 1
        row.delete()
    return moved


@receiver(post_save, sender=Tournament, dispatch_uid="core.fields.types.seed")
def _seed_new_tournament(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        ensure(instance)
