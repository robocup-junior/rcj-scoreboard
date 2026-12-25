"""Inspection checklists as data: making, copying, naming and deleting them.

The site library (``inspection/library/rcj-templates.json``, loaded as ``ChecklistTemplate`` rows
with no tournament) is the only source of templates. ``seed_checklist`` copies one into a
tournament as an editable ``ChecklistTemplate``; the items keep their keys, so inspections
recorded before still match. A version row is written only when the content changed
(``ChecklistTemplate.current_version``).
"""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import transaction

from core.models import League
from core.names import copied, free_name
from core.roles import Cap
from inspection.library import ITEM_FIELDS, LIBRARY, bundled, load_missing
from inspection.models import (
    ChecklistItem,
    ChecklistTemplate,
    InspectionPoint,
    LeagueInspection,
)
from inspection.nav import sports_holding
from inspection.points import (
    PointError,
    league_checklist_name,
    own_checklist,
    remove_point,
    set_checklist,
)

#: The sport each rulebook category belongs to.
SPORT_OF = {
    category: sport
    for sport, categories in LeagueInspection.CATEGORY_CHOICES_BY_LEAGUE_TYPE.items()
    for category in categories
}


def library_row(template_key: str) -> ChecklistTemplate | None:
    """The site library row of the rulebook category ``template_key`` (the oldest when several
    carry it). Only the bundled templates and the rows of a category loaded from them carry a
    key: a library Copy has none. Reads only; ``ensure_library_row`` loads what is missing.
    ``None`` for a category without one."""
    return LIBRARY.rows().filter(template_key=template_key).order_by("pk").first()


def ensure_library_row(template_key: str) -> ChecklistTemplate | None:
    """``library_row``, loading the bundled templates of that category that are missing (and only
    those: no other row is touched) when no row has the key."""
    row = library_row(template_key)
    if row is None and load_missing(template_key):
        row = library_row(template_key)
    return row


def rulebook_criteria(category: str) -> list:
    """The checks of the library row of ``category``: what an inspection without a checklist of
    its own is read against. With every row of the category deleted, the checks of its bundled
    template, read from the file (nothing is written); empty for a category with neither."""
    row = library_row(category)
    if row is not None:
        items = list(row.items.all())
    else:
        entry = min(
            (t for t in bundled() if t["template_key"] == category),
            key=lambda t: t["name"],
            default=None,
        )
        items = [
            ChecklistItem(key=d["key"], **{f: d[f] for f in ITEM_FIELDS})
            for d in (entry["items"] if entry else [])
        ]
    return [c for c in (item.criterion() for item in items if item.active) if c]


@transaction.atomic
def seed_checklist(tournament, template_key: str, name: str = "") -> ChecklistTemplate:
    """A checklist of ``tournament`` copied from the library row of ``template_key``.

    ``name`` defaults to the template's name. A category without a library row gets an
    empty checklist. Raises ``KeyError`` for an unknown category and ``ValueError`` when the
    tournament already has a checklist of that name.
    """
    sport = SPORT_OF[template_key]
    row = ensure_library_row(template_key)
    name = name or (row.name if row else LeagueInspection.Category(template_key).label)
    if row is not None:
        return LIBRARY.copy(row, tournament, name=_free_name(tournament, name))
    return ChecklistTemplate.objects.create(
        tournament=tournament,
        name=_free_name(tournament, name),
        sport=sport,
        template_key=template_key,
    )


def ensure_league_checklist(league: League, template_key: str) -> ChecklistTemplate:
    """The league's own checklist, copied from ``template_key`` when it has none yet."""
    return own_checklist(league) or seed_checklist(
        league.tournament, template_key, league_checklist_name(league)
    )


def _free_name(tournament, name: str, sport: str | None = None) -> str:
    """``name`` tidied, or ``ValueError`` when it is empty, too long or taken: in the tournament,
    or, for a library row (``tournament`` empty), in its sport (the database's rule)."""
    name = " ".join((name or "").split())
    if not name:
        raise ValueError("Give the checklist a name.")
    if len(name) > ChecklistTemplate._meta.get_field("name").max_length:
        raise ValueError("That name is too long.")
    taken = LIBRARY.rows(tournament).filter(name__iexact=name)
    if tournament is None:
        taken = taken.filter(sport=sport)
    if taken.exists():
        owner = "The tournament" if tournament is not None else "The library"
        raise ValueError(f"{owner} already has a checklist called {name}.")
    return name


@transaction.atomic
def create_checklist(tournament, *, name, sport, copy_of=None):
    """A new checklist: as a copy of ``copy_of`` (in ``sport``, else its own) or blank. Raises
    ``ValueError`` with the text the page shows."""
    if copy_of is not None:
        sport = sport or copy_of.sport
    name = _free_name(tournament, name, sport)
    if copy_of is not None:
        return LIBRARY.copy(copy_of, tournament, name=name, sport=sport, source=None)
    if sport not in League.Type.values:
        raise ValueError("Choose what the league plays.")
    return ChecklistTemplate.objects.create(tournament=tournament, name=name, sport=sport)


def copy_name(tournament, original: ChecklistTemplate) -> str:
    """ "<name without ' checklist'> (copy)", numbered when that is taken, with the original's
    name cut to fit the column."""
    base = original.name.removesuffix(" checklist")
    taken = LIBRARY.rows(tournament).values_list("name", flat=True)
    max_length = ChecklistTemplate._meta.get_field("name").max_length
    return free_name([*taken, base[:max_length]], base, max_length, copied)


def configures(staff, sport: str) -> bool:
    """Whether ``staff`` may configure inspections of ``sport``."""
    return bool(sports_holding(staff, (Cap.LEAGUE_CONFIGURE,), [sport]))


def changeable(checklists, staff) -> set[int]:
    """The ids of those of ``checklists`` that ``staff`` may change, in one query. Changing or
    deleting a checklist needs the capability in its own sport and, once leagues use it, in every
    attached league too.

    Inactive points count too: archiving switches those points along with active ones.
    A Soccer point may use a Rescue checklist; Soccer rights alone still do not change it.
    """
    refused = {
        point.checklist_id
        for point in InspectionPoint.objects.filter(checklist__in=checklists).select_related(
            "league"
        )
        if Cap.LEAGUE_CONFIGURE not in staff.caps(point.league)
    }
    return {c.pk for c in checklists if c.pk not in refused and configures(staff, c.sport)}


def can_change(checklist: ChecklistTemplate, staff) -> bool:
    return checklist.pk in changeable([checklist], staff)


def archive_checklist(checklist: ChecklistTemplate) -> None:
    """Delete ``checklist`` from the lists; its versions stay for the records. A checklist that
    active points use goes through ``delete_in_use``, which switches those points first."""
    checklist.archived = True
    checklist.save(update_fields=["archived"])


def points_using(checklist: ChecklistTemplate) -> list[InspectionPoint]:
    """The active points that use ``checklist``, in league order, then the league's own order."""
    return list(
        InspectionPoint.objects.filter(checklist=checklist, active=True)
        .select_related("league")
        .order_by("league__order", "league__name", "order", "pk")
    )


def replacement_choices(checklist: ChecklistTemplate) -> list[ChecklistTemplate]:
    """The checklists the leagues using ``checklist`` can switch to when it is deleted: the
    tournament's other live checklists of the same sport, by name."""
    return sorted(
        ChecklistTemplate.objects.filter(
            tournament_id=checklist.tournament_id, sport=checklist.sport, archived=False
        ).exclude(pk=checklist.pk),
        key=lambda c: (c.name.casefold(), c.pk),
    )


@transaction.atomic
def delete_in_use(
    checklist: ChecklistTemplate, replacement_id: int | None
) -> tuple[int, ChecklistTemplate | None]:
    """Delete ``checklist`` while active points use it. With ``replacement_id`` those points
    switch to that checklist, as picking it on the Setup tab does (``points.set_checklist``);
    with ``None`` ("No inspections") they are removed as the Setup tab's Remove removes them
    (``points.remove_point``: a point with recorded inspections is switched off and keeps
    them). Then the checklist is archived like an unused one; recorded inspections keep their
    versions. One save or delete at a time, so each reaches the audit log.

    Returns the replacement and a count of leagues: with a replacement, the leagues that now
    use it; with "No inspections", the leagues left without any active point. Raises
    ``PointError`` (and changes nothing) when the replacement is not one of
    ``replacement_choices`` or a point refuses the change."""
    using = points_using(checklist)
    leagues = {point.league_id for point in using}
    replacement = None
    if replacement_id is not None:
        replacement = next(
            (c for c in replacement_choices(checklist) if c.pk == replacement_id), None
        )
        if replacement is None:
            raise PointError("Pick a checklist.")
    try:
        for point in using:
            if replacement is None:
                remove_point(point)
            else:
                set_checklist(point, replacement.pk)
    except ValidationError:
        raise PointError("Pick a checklist.") from None
    archive_checklist(checklist)
    if replacement is not None:
        return len(leagues), replacement
    still = InspectionPoint.objects.filter(league_id__in=leagues, active=True)
    return len(leagues - set(still.values_list("league_id", flat=True))), None
