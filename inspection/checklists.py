"""Inspection checklists as data (INS-2, INS-3 a): copying them from the site library.

The site library (``inspection/library/rcj-templates.json``, loaded as ``ChecklistTemplate`` rows
with no tournament) is the only source of templates. ``seed_checklist`` copies one into a
tournament as an editable ``ChecklistTemplate``; the items keep their keys, so inspections
recorded before still match. A version row is written only when the content changed
(``ChecklistTemplate.current_version``).
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.shortcuts import get_object_or_404

from core.models import League
from core.roles import Cap
from inspection.models import (
    ChecklistItem,
    ChecklistTemplate,
    InspectionPoint,
    LeagueInspection,
)

#: The sport each rulebook category belongs to.
SPORT_OF = {
    category: sport
    for sport, categories in LeagueInspection.CATEGORY_CHOICES_BY_LEAGUE_TYPE.items()
    for category in categories
}


def default_name(template_key: str) -> str:
    return LeagueInspection.Category(template_key).label


def library_row(template_key: str) -> ChecklistTemplate | None:
    """The site library row of the rulebook category ``template_key`` (the first by name when a
    category has several, like Rescue's three), loading the bundled library first when the
    library is empty. ``None`` for a category without one (OnStage)."""
    from inspection.library import import_bundled

    rows = ChecklistTemplate.objects.filter(tournament__isnull=True, archived=False)
    if not rows.exists():
        import_bundled()
    return rows.filter(template_key=template_key).order_by("name").first()


def rulebook_criteria(category: str) -> list:
    """The checks of the library row of ``category``: what an inspection without a checklist of
    its own is read against. Empty when the category has no row."""
    row = library_row(category)
    if row is None:
        return []
    return [c for c in (item.criterion() for item in row.items.all() if item.active) if c]


@transaction.atomic
def seed_checklist(tournament, template_key: str, name: str = "") -> ChecklistTemplate:
    """A checklist of ``tournament`` copied from the library row of ``template_key``.

    ``name`` defaults to the template's name. A category without a library row (OnStage) gets an
    empty checklist. Raises ``KeyError`` for an unknown category and ``ValueError`` when the
    tournament already has a checklist of that name.
    """
    from inspection.templates_lib import copy_one

    sport = SPORT_OF[template_key]
    row = library_row(template_key)
    name = name or (row.name if row else default_name(template_key))
    if row is not None:
        return copy_one(row, tournament, _free_name(tournament, name))
    return ChecklistTemplate.objects.create(
        tournament=tournament,
        name=_free_name(tournament, name),
        sport=sport,
        template_key=template_key,
    )


def seed_league_checklist(league: League, template_key: str) -> ChecklistTemplate:
    """The league's own checklist: "<League name> checklist", copied from ``template_key``."""
    return seed_checklist(league.tournament, template_key, f"{league.name} checklist")


def points_for(league: League) -> list[InspectionPoint]:
    """The league's active inspection points in order. Nothing is made up: a league with no
    point is not inspected."""
    return list(
        InspectionPoint.objects.filter(league=league, active=True)
        .select_related("checklist")
        .order_by("order", "pk")
    )


def point_for_recording(league: League, occasion: str | None = None) -> InspectionPoint | None:
    """The point an inspection recorded now is made at: for an occasion (a match or run), the
    league's "before each" point; otherwise the first point that is not "before each", else
    that one. ``None`` when the league has no active point."""
    points = points_for(league)
    per_occasion = [p for p in points if p.moment == InspectionPoint.Moment.BEFORE_EACH]
    others = [p for p in points if p.moment != InspectionPoint.Moment.BEFORE_EACH]
    ordered = per_occasion + others if occasion else others + per_occasion
    return ordered[0] if ordered else None


def checklist_for(league: League, occasion: str | None = None) -> ChecklistTemplate | None:
    """The checklist inspectors work through for ``league`` (for ``occasion`` when given): the
    checklist of ``point_for_recording``. ``None`` when the league has no point or the point
    has no checklist (the recording then reads the rulebook template of the league's
    category)."""
    point = point_for_recording(league, occasion)
    return point.checklist if point is not None and point.checklist_id else None


# -- managing checklists (W3-C2) ---------------------------------------------------------------


def _free_name(tournament, name: str) -> str:
    name = " ".join((name or "").split())
    if not name:
        raise ValueError("Give the checklist a name.")
    if len(name) > ChecklistTemplate._meta.get_field("name").max_length:
        raise ValueError("That name is too long.")
    if ChecklistTemplate.objects.filter(
        tournament=tournament, name__iexact=name, archived=False
    ).exists():
        owner = "The tournament" if tournament is not None else "The library"
        raise ValueError(f"{owner} already has a checklist called {name}.")
    return name


#: The ``ChecklistItem`` columns a copy of an item carries.
ITEM_COPY_FIELDS = (
    "key",
    "label",
    "kind",
    "unit",
    "limit",
    "expected",
    "rule",
    "choices",
    "passing",
    "measured_allowance",
    "position",
    "active",
)


@transaction.atomic
def create_checklist(tournament, *, name, sport, copy_of=None):
    """A new checklist: as a copy of ``copy_of`` or blank (a library template is copied with
    ``inspection.templates_lib.copy_to_tournament``). Raises ``ValueError`` with the text the
    page shows."""
    name = _free_name(tournament, name)
    template_key = ""
    if copy_of is not None:
        sport, template_key = copy_of.sport, copy_of.template_key
    elif sport not in League.Type.values:
        raise ValueError("Choose what the league plays.")
    checklist = ChecklistTemplate.objects.create(
        tournament=tournament, name=name, sport=sport, template_key=template_key
    )
    if copy_of is not None:
        for item in copy_of.items.all():
            ChecklistItem.objects.create(
                checklist=checklist,
                **{field: getattr(item, field) for field in ITEM_COPY_FIELDS},
            )
    return checklist


def copy_name(tournament, original: ChecklistTemplate) -> str:
    """ "<name without ' checklist'> (copy)", numbered when that is taken."""
    base = original.name.removesuffix(" checklist")
    name, n = f"{base} (copy)", 2
    while ChecklistTemplate.objects.filter(
        tournament=tournament, name__iexact=name, archived=False
    ).exists():
        name, n = f"{base} (copy {n})", n + 1
    return name


def _item_key(checklist, label: str) -> str:
    from django.utils.text import slugify

    base = (slugify(label).replace("-", "_") or "item")[:50]
    taken = set(checklist.items.values_list("key", flat=True))
    key, n = base, 2
    while key in taken:
        key, n = f"{base}_{n}", n + 1
    return key


ADDABLE_KINDS = (
    (ChecklistItem.Kind.BOOL, "Yes / no"),
    (ChecklistItem.Kind.NUMBER, "Number"),
    (ChecklistItem.Kind.NOTICE, "Notice for the team"),
)


@transaction.atomic
def add_item(checklist, *, label, kind, unit="", limit=None, rule="") -> ChecklistItem:
    label = " ".join((label or "").split())
    if not label:
        raise ValueError("Enter the text of the item.")
    if kind not in {k for k, _ in ADDABLE_KINDS}:
        raise ValueError("Pick the kind of item.")
    last = checklist.items.order_by("-position").values_list("position", flat=True).first()
    return ChecklistItem.objects.create(
        checklist=checklist,
        key=_item_key(checklist, label),
        label=label[:200],
        kind=kind,
        unit=unit[:16] if kind == ChecklistItem.Kind.NUMBER else "",
        limit=limit if kind == ChecklistItem.Kind.NUMBER else None,
        rule=rule[:200] if kind != ChecklistItem.Kind.NOTICE else "",
        position=0 if last is None else last + 1,
    )


@transaction.atomic
def update_item(item, *, label, rule, unit, limit, active) -> ChecklistItem:
    label = " ".join((label or "").split())
    if not label:
        raise ValueError("Enter the text of the item.")
    item.label = label[:200]
    item.active = active
    if item.kind != ChecklistItem.Kind.NOTICE:
        item.rule = (rule or "")[:200]
    if item.kind in (ChecklistItem.Kind.NUMBER, ChecklistItem.Kind.BATTERY):
        item.unit = (unit or "")[:16]
        item.limit = limit
    item.save()
    return item


@transaction.atomic
def move_item(item, direction: int) -> None:
    """Swap ``item`` with its neighbour (``direction`` -1 up, +1 down), renumbering so the
    positions are distinct."""
    items = list(item.checklist.items.order_by("position", "pk"))
    index = next(i for i, other in enumerate(items) if other.pk == item.pk)
    target = index + direction
    if not 0 <= target < len(items):
        return
    items[index], items[target] = items[target], items[index]
    for position, other in enumerate(items):
        if other.position != position:
            other.position = position
            other.save(update_fields=["position"])


def parse_limit(raw) -> float | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return float(Decimal(raw))
    except InvalidOperation:
        raise ValueError("A limit is a number.") from None


def apply_edit_action(checklist: ChecklistTemplate, post) -> str:
    """One action of the checklist editor (tournament page and site library page): rename, add
    an item, save an item, move an item. Returns the message to show ("" for a move). Raises
    ``ValueError`` with the text the page shows, and ``KeyError`` for an unknown action."""
    action = post.get("action", "")
    if action == "rename":
        name = post.get("name", "").strip()
        if name.lower() != checklist.name.lower():
            name = _free_name(checklist.tournament, name)
        checklist.name = name
        checklist.save(update_fields=["name"])
        return "Renamed."
    if action == "add_item":
        add_item(
            checklist,
            label=post.get("label", ""),
            kind=post.get("kind", ""),
            unit=post.get("unit", ""),
            limit=parse_limit(post.get("limit")),
            rule=post.get("rule", ""),
        )
        return "Item added."
    if action in ("update_item", "move_up", "move_down"):
        item = get_object_or_404(ChecklistItem, pk=int(post.get("item") or 0), checklist=checklist)
        if action == "update_item":
            update_item(
                item,
                label=post.get("label", ""),
                rule=post.get("rule", ""),
                unit=post.get("unit", ""),
                limit=parse_limit(post.get("limit")),
                active=post.get("active") == "1",
            )
            return "Item saved."
        move_item(item, -1 if action == "move_up" else 1)
        return ""
    raise KeyError(action)


def can_change(checklist: ChecklistTemplate, staff) -> bool:
    """Unused lists keep generic setup access; used lists need every attached league's access.

    Inactive points count too: archiving switches those points along with active ones.
    The checklist's league type is classification, not ownership.
    """
    leagues = list(League.objects.filter(inspection_points__checklist=checklist).distinct())
    if not leagues:
        return Cap.LEAGUE_CONFIGURE in staff.caps()
    return all(Cap.LEAGUE_CONFIGURE in staff.caps(league) for league in leagues)


def used_by(checklist: ChecklistTemplate) -> list[str]:
    """Abbreviations of the leagues whose active points use ``checklist``."""
    out: list[str] = []
    for abbrev in (
        InspectionPoint.objects.filter(checklist=checklist, active=True)
        .order_by("league__order", "league__name")
        .values_list("league__abbrev", flat=True)
    ):
        if abbrev not in out:
            out.append(abbrev)
    return out


@transaction.atomic
def archive_checklist(
    checklist: ChecklistTemplate, replacement=None, *, no_inspections: bool = False
) -> int:
    """Delete ``checklist`` from the lists (its versions stay for the records). Points that use
    it switch to ``replacement`` first, or, with ``no_inspections``, are removed the way the
    setup page's "No inspections" choice removes them (a point with records is switched off and
    keeps them); returns how many leagues switched. Raises ``ValueError`` when points use it
    and there is neither."""
    from inspection.points import remove_point

    points = list(InspectionPoint.objects.filter(checklist=checklist).select_related("league"))
    if points and replacement is None and not no_inspections:
        raise ValueError("Pick the checklist these leagues switch to.")
    if no_inspections:
        # Counted first: remove_point switches a point with records off in place.
        switched = len({p.league_id for p in points if p.active})
        for point in points:
            if point.active:
                remove_point(point)
        checklist.archived = True
        checklist.save(update_fields=["archived"])
        return switched
    for point in points:
        point.checklist = replacement
        point.save(update_fields=["checklist"])
    checklist.archived = True
    checklist.save(update_fields=["archived"])
    return len({p.league_id for p in points if p.active})
