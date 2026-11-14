"""Inspection checklists as data (INS-2, INS-3 a): seeding them from the rulebook templates.

``soccer.inspection_criteria.TEMPLATES`` stays as seed data. ``seed_checklist`` copies one into
a tournament as an editable ``InspectionChecklist``; the items keep today's ``criterion_key``s, so
inspections recorded before still match. A version row is written only when the content changed
(``InspectionChecklist.current_version``).
"""

from __future__ import annotations

from django.db import transaction

from core.models import League
from core.roles import Cap
from soccer.inspection_criteria import BATTERY, BOOL, CHOICE, NUMBER, TEMPLATES
from soccer.models import (
    InspectionChecklist,
    InspectionChecklistItem,
    InspectionPoint,
    LeagueInspectionProfile,
)

#: The league type each template belongs to.
LEAGUE_TYPE_OF = {
    category: league_type
    for league_type, categories in LeagueInspectionProfile.CATEGORY_CHOICES_BY_LEAGUE_TYPE.items()
    for category in categories
}

_KINDS = {
    NUMBER: InspectionChecklistItem.Kind.NUMBER,
    BOOL: InspectionChecklistItem.Kind.BOOL,
    BATTERY: InspectionChecklistItem.Kind.BATTERY,
    CHOICE: InspectionChecklistItem.Kind.CHOICE,
}


def default_name(template_key: str) -> str:
    return LeagueInspectionProfile.Category(template_key).label


@transaction.atomic
def seed_checklist(tournament, template_key: str, name: str = "") -> InspectionChecklist:
    """A checklist of ``tournament`` copied from the rulebook template ``template_key``.

    ``name`` defaults to the template's name. Raises ``KeyError`` for an unknown template and
    ``ValueError`` when the tournament already has a checklist of that name.
    """
    criteria = TEMPLATES[template_key]
    name = name or default_name(template_key)
    if InspectionChecklist.objects.filter(
        tournament=tournament, name=name, archived=False
    ).exists():
        raise ValueError(f"The tournament already has a checklist called {name!r}.")
    checklist = InspectionChecklist.objects.create(
        tournament=tournament,
        name=name,
        league_type=LEAGUE_TYPE_OF[template_key],
        template_key=template_key,
    )
    # One row at a time, so each item reaches the audit log.
    for position, criterion in enumerate(criteria):
        InspectionChecklistItem.objects.create(
            checklist=checklist,
            key=criterion.key,
            label=criterion.label,
            kind=_KINDS[criterion.kind],
            unit=criterion.unit,
            limit=criterion.limit,
            expected=criterion.expected,
            rule=criterion.rule,
            measured_allowance=criterion.measured_allowance,
            # A choice carries its answers and the ones that pass (JSON: lists, in order).
            choices=[list(pair) for pair in criterion.choices],
            passing=sorted(criterion.passing),
            position=position,
        )
    return checklist


def seed_league_checklist(league: League, template_key: str) -> InspectionChecklist:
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


def point_for_recording(league: League, match=None) -> InspectionPoint | None:
    """The point an inspection recorded now is made at: for a match, the league's "before each
    match" point; otherwise the first point that is not "before each match", else that one.
    ``None`` when the league has no active point."""
    points = points_for(league)
    per_match = [p for p in points if p.moment == InspectionPoint.Moment.BEFORE_EACH_MATCH]
    others = [p for p in points if p.moment != InspectionPoint.Moment.BEFORE_EACH_MATCH]
    ordered = per_match + others if match is not None else others + per_match
    return ordered[0] if ordered else None


def checklist_for(league: League, match=None) -> InspectionChecklist | None:
    """The checklist inspectors work through for ``league`` (for ``match`` when given): the
    checklist of ``point_for_recording``. ``None`` when the league has no point or the point
    has no checklist (the recording then reads the rulebook template of the league's
    category)."""
    point = point_for_recording(league, match)
    return point.checklist if point is not None and point.checklist_id else None


# -- managing checklists (W3-C2) ---------------------------------------------------------------


def _free_name(tournament, name: str) -> str:
    name = " ".join((name or "").split())
    if not name:
        raise ValueError("Give the checklist a name.")
    if len(name) > InspectionChecklist._meta.get_field("name").max_length:
        raise ValueError("That name is too long.")
    if InspectionChecklist.objects.filter(
        tournament=tournament, name__iexact=name, archived=False
    ).exists():
        raise ValueError(f"The tournament already has a checklist called {name}.")
    return name


@transaction.atomic
def create_checklist(tournament, *, name, league_type, template_key="", copy_of=None):
    """A new checklist: from a rulebook template, as a copy of ``copy_of``, or blank.
    Raises ``ValueError`` with the text the page shows."""
    name = _free_name(tournament, name)
    if copy_of is not None:
        league_type, template_key = copy_of.league_type, copy_of.template_key
    elif template_key:
        if template_key not in TEMPLATES:
            raise ValueError("Pick a template.")
        league_type = LEAGUE_TYPE_OF[template_key]
    elif league_type not in League.Type.values:
        raise ValueError("Choose what the league plays.")
    checklist = InspectionChecklist.objects.create(
        tournament=tournament, name=name, league_type=league_type, template_key=template_key
    )
    if copy_of is not None:
        for item in copy_of.items.all():
            InspectionChecklistItem.objects.create(
                checklist=checklist,
                key=item.key,
                label=item.label,
                kind=item.kind,
                unit=item.unit,
                limit=item.limit,
                expected=item.expected,
                rule=item.rule,
                choices=item.choices,
                passing=item.passing,
                measured_allowance=item.measured_allowance,
                position=item.position,
                active=item.active,
            )
    elif template_key:
        for position, criterion in enumerate(TEMPLATES[template_key]):
            InspectionChecklistItem.objects.create(
                checklist=checklist,
                key=criterion.key,
                label=criterion.label,
                kind=_KINDS[criterion.kind],
                unit=criterion.unit,
                limit=criterion.limit,
                expected=criterion.expected,
                rule=criterion.rule,
                measured_allowance=criterion.measured_allowance,
                choices=[list(pair) for pair in criterion.choices],
                passing=sorted(criterion.passing),
                position=position,
            )
    return checklist


def copy_name(tournament, original: InspectionChecklist) -> str:
    """ "<name without ' checklist'> (copy)", numbered when that is taken."""
    base = original.name.removesuffix(" checklist")
    name, n = f"{base} (copy)", 2
    while InspectionChecklist.objects.filter(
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
    (InspectionChecklistItem.Kind.BOOL, "Yes / no"),
    (InspectionChecklistItem.Kind.NUMBER, "Number"),
    (InspectionChecklistItem.Kind.NOTICE, "Notice for the team"),
)


@transaction.atomic
def add_item(checklist, *, label, kind, unit="", limit=None, rule="") -> InspectionChecklistItem:
    label = " ".join((label or "").split())
    if not label:
        raise ValueError("Enter the text of the item.")
    if kind not in {k for k, _ in ADDABLE_KINDS}:
        raise ValueError("Pick the kind of item.")
    last = checklist.items.order_by("-position").values_list("position", flat=True).first()
    return InspectionChecklistItem.objects.create(
        checklist=checklist,
        key=_item_key(checklist, label),
        label=label[:200],
        kind=kind,
        unit=unit[:16] if kind == InspectionChecklistItem.Kind.NUMBER else "",
        limit=limit if kind == InspectionChecklistItem.Kind.NUMBER else None,
        rule=rule[:200] if kind != InspectionChecklistItem.Kind.NOTICE else "",
        position=0 if last is None else last + 1,
    )


@transaction.atomic
def update_item(item, *, label, rule, unit, limit, active) -> InspectionChecklistItem:
    label = " ".join((label or "").split())
    if not label:
        raise ValueError("Enter the text of the item.")
    item.label = label[:200]
    item.active = active
    if item.kind != InspectionChecklistItem.Kind.NOTICE:
        item.rule = (rule or "")[:200]
    if item.kind in (InspectionChecklistItem.Kind.NUMBER, InspectionChecklistItem.Kind.BATTERY):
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


def can_change(checklist: InspectionChecklist, staff) -> bool:
    """Unused lists keep generic setup access; used lists need every attached league's access.

    Inactive points count too: archiving switches those points along with active ones.
    The checklist's league type is classification, not ownership.
    """
    leagues = list(League.objects.filter(inspection_points__checklist=checklist).distinct())
    if not leagues:
        return Cap.LEAGUE_CONFIGURE in staff.caps()
    return all(Cap.LEAGUE_CONFIGURE in staff.caps(league) for league in leagues)


def used_by(checklist: InspectionChecklist) -> list[str]:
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
    checklist: InspectionChecklist, replacement=None, *, no_inspections: bool = False
) -> int:
    """Delete ``checklist`` from the lists (its versions stay for the records). Points that use
    it switch to ``replacement`` first, or, with ``no_inspections``, are removed the way the
    setup page's "No inspections" choice removes them (a point with records is switched off and
    keeps them); returns how many leagues switched. Raises ``ValueError`` when points use it
    and there is neither."""
    from soccer.inspection_points import remove_point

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
