"""Inspection checklists as data (INS-2, INS-3 a): seeding them from the rulebook templates.

``soccer.inspection_criteria.TEMPLATES`` stays as seed data. ``seed_checklist`` copies one into
a tournament as an editable ``InspectionChecklist``; the items keep today's ``criterion_key``s, so
inspections recorded before still match. A version row is written only when the content changed
(``InspectionChecklist.current_version``).
"""

from __future__ import annotations

from django.db import transaction

from core.models import League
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
    if InspectionChecklist.objects.filter(tournament=tournament, name=name).exists():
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
