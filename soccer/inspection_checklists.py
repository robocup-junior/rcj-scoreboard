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


def _own_or_template_checklist(league: League) -> InspectionChecklist | None:
    """The league's own "<League> checklist", else the tournament's checklist seeded from the
    profile's category; ``None`` when neither exists."""
    own = InspectionChecklist.objects.filter(
        tournament_id=league.tournament_id, name=f"{league.name} checklist"
    ).first()
    if own is not None:
        return own
    profile = LeagueInspectionProfile.objects.filter(league=league).first()
    if profile is None:
        return None
    return (
        InspectionChecklist.objects.filter(
            tournament_id=league.tournament_id, template_key=profile.category
        )
        .order_by("pk")
        .first()
    )


def points_for(league: League) -> list[InspectionPoint]:
    """The league's inspection points in order: the stored ones, else one unsaved point derived
    from the profile's ``mode`` (so a league made later has a point without a row). An
    inspectable league always has at least one; a league with no profile has none."""
    stored = list(
        InspectionPoint.objects.filter(league=league)
        .select_related("checklist")
        .order_by("order", "pk")
    )
    if stored:
        return stored
    profile = LeagueInspectionProfile.objects.filter(league=league).first()
    if profile is None:
        return []
    moment, name = InspectionPoint.FROM_MODE[profile.mode]
    return [
        InspectionPoint(
            league=league,
            name=name,
            moment=moment,
            order=0,
            checklist=_own_or_template_checklist(league),
        )
    ]


def checklist_for(league: League) -> InspectionChecklist | None:
    """The checklist inspectors work through for ``league``: the first point's, else the league's
    own "<League> checklist", else the tournament's checklist of the profile's category.
    ``None`` while the tournament has no checklist rows (the recording still reads the rulebook
    template then)."""
    for point in points_for(league)[:1]:
        if point.checklist_id:
            return point.checklist
    return _own_or_template_checklist(league)
