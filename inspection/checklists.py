"""Inspection checklists as data (INS-2, INS-3 a): copying them from the site library.

The site library (``inspection/library/rcj-templates.json``, loaded as ``ChecklistTemplate`` rows
with no tournament) is the only source of templates. ``seed_checklist`` copies one into a
tournament as an editable ``ChecklistTemplate``; the items keep their keys, so inspections
recorded before still match. A version row is written only when the content changed
(``ChecklistTemplate.current_version``).
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from core.models import League
from core.roles import Cap
from inspection.models import (
    ChecklistItem,
    ChecklistTemplate,
    InspectionPoint,
    LeagueInspection,
)
from inspection.nav import sports_holding

#: The sport each rulebook category belongs to.
SPORT_OF = {
    category: sport
    for sport, categories in LeagueInspection.CATEGORY_CHOICES_BY_LEAGUE_TYPE.items()
    for category in categories
}


def default_name(template_key: str) -> str:
    return LeagueInspection.Category(template_key).label


def library_row(template_key: str) -> ChecklistTemplate | None:
    """The site library row of the rulebook category ``template_key`` (the oldest when several
    carry it). Only the bundled templates and the rows of a category loaded from them carry a
    key: a library Copy has none. Reads only; ``ensure_library_row`` loads what is missing.
    ``None`` for a category without one."""
    return (
        ChecklistTemplate.objects.filter(
            tournament__isnull=True, archived=False, template_key=template_key
        )
        .order_by("pk")
        .first()
    )


def ensure_library_row(template_key: str) -> ChecklistTemplate | None:
    """``library_row``, loading the bundled templates of that category that are missing (and only
    those: no other row is touched) when no row has the key."""
    from inspection.library import load_missing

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
        from inspection.library import ITEM_FIELDS, bundled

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
    checklist of ``point_for_recording``. ``None`` when the league has no point."""
    point = point_for_recording(league, occasion)
    return point.checklist if point is not None else None


# -- managing checklists (W3-C2) ---------------------------------------------------------------


def _name_taken(tournament, name: str, sport: str | None = None) -> bool:
    """Whether a live checklist of ``tournament`` (or, for the library, of ``sport``) has
    ``name``."""
    taken = ChecklistTemplate.objects.filter(
        tournament=tournament, name__iexact=name, archived=False
    )
    if tournament is None and sport:
        taken = taken.filter(sport=sport)
    return taken.exists()


def _free_name(tournament, name: str, sport: str | None = None) -> str:
    """``name`` tidied, or ``ValueError`` when it is empty, too long or taken: in the tournament,
    or, for a library row (``tournament`` empty), in its sport (the database's rule)."""
    name = " ".join((name or "").split())
    if not name:
        raise ValueError(_("Give the checklist a name."))
    if len(name) > ChecklistTemplate._meta.get_field("name").max_length:
        raise ValueError(_("That name is too long."))
    if _name_taken(tournament, name, sport):
        text = (
            _("The tournament already has a checklist called %(name)s.")
            if tournament is not None
            else _("The library already has a checklist called %(name)s.")
        )
        raise ValueError(text % {"name": name})
    return name


def copy_row_fields(source: ChecklistTemplate) -> dict:
    """The checklist-level columns a copy carries: the rulebook template, the team photo and
    the robot photo slots."""
    return {
        "template_key": source.template_key,
        "team_photo": source.team_photo,
        "photo_slots": [dict(slot) for slot in source.photo_slots],
    }


@transaction.atomic
def copy_checklist(
    source, tournament, name, *, link=None, archived=False, sport=None, template_key=None
) -> ChecklistTemplate:
    """A copy of ``source`` in ``tournament`` called ``name`` (the caller made sure it is free),
    with its items, in ``sport`` (the source's by default); ``link`` is the library row it counts
    as copied from; ``template_key`` replaces the source's rulebook category when given. One row
    at a time, so each reaches the audit log."""
    copy = ChecklistTemplate.objects.create(
        tournament=tournament,
        source=link,
        name=name,
        sport=sport or source.sport,
        archived=archived,
        **{
            **copy_row_fields(source),
            **({} if template_key is None else {"template_key": template_key}),
        },
    )
    for item in source.items.all():
        ChecklistItem.objects.create(
            checklist=copy, pending_review=item.pending_review, **item.as_dict()
        )
    return copy


@transaction.atomic
def create_checklist(tournament, *, name, sport, copy_of=None):
    """A new checklist: as a copy of ``copy_of`` (in ``sport``, else its own) or blank (a library
    template is copied with ``inspection.templates_lib.copy_to_tournament``). Raises
    ``ValueError`` with the text the page shows."""
    if copy_of is not None:
        sport = sport or copy_of.sport
    name = _free_name(tournament, name, sport)
    if copy_of is not None:
        return copy_checklist(copy_of, tournament, name, sport=sport)
    if sport not in League.Type.values:
        raise ValueError(_("Choose what the league plays."))
    return ChecklistTemplate.objects.create(tournament=tournament, name=name, sport=sport)


def copy_name(tournament, original: ChecklistTemplate) -> str:
    """ "<name without ' checklist'> (copy)", numbered when that is taken."""
    from core.web.library_copy import free_name

    base = original.name.removesuffix(" checklist")
    taken = ChecklistTemplate.objects.filter(tournament=tournament).values_list("name", flat=True)
    return free_name(
        taken, base, ChecklistTemplate._meta.get_field("name").max_length, copy_suffix=True
    )


def library_rows():
    """The site rows, in list order."""
    return ChecklistTemplate.objects.filter(tournament__isnull=True, archived=False).order_by(
        "sport", "name"
    )


def copy_one(site, tournament, name: str) -> ChecklistTemplate:
    """A copy of ``site`` in ``tournament`` called ``name``, linked to its source."""
    return copy_checklist(site, tournament, name, link=site)


@transaction.atomic
def copy_to_tournament(site_rows, tournament) -> list[ChecklistTemplate]:
    """An editable copy of each of ``site_rows`` in ``tournament``, linked to its source."""
    copies = []
    for site in site_rows:
        try:
            name = _free_name(tournament, site.name)
        except ValueError:
            name = copy_name(tournament, site)
        copies.append(copy_one(site, tournament, name))
    return copies


def copy_in_library(site: ChecklistTemplate) -> ChecklistTemplate:
    """A new library row ``Copy of <name>`` (unique in its sport) with the items and photo slots."""
    from core.web.library_copy import library_copy_name

    taken = library_rows().filter(sport=site.sport).values_list("name", flat=True)
    name = library_copy_name(taken, site.name, ChecklistTemplate._meta.get_field("name").max_length)
    return copy_checklist(site, None, name, template_key="")


@transaction.atomic
def update_from_library(copy: ChecklistTemplate) -> None:
    """Replace the items of the tournament copy with its library row's current items."""
    site = copy.source
    if site is None:
        raise ValueError("This checklist was not copied from the library.")  # not translated
    row_fields = copy_row_fields(site)
    for name, value in row_fields.items():
        setattr(copy, name, value)
    copy.save(update_fields=list(row_fields))
    existing = {item.key: item for item in copy.items.all()}
    wanted = set()
    for source_item in site.items.all():
        wanted.add(source_item.key)
        fields = {**source_item.as_dict(), "pending_review": source_item.pending_review}
        item = existing.get(source_item.key)
        if item is None:
            ChecklistItem.objects.create(checklist=copy, **fields)
            continue
        changed = [name for name in fields if getattr(item, name) != fields[name]]
        for name in changed:
            setattr(item, name, fields[name])
        if changed:
            item.save()
    for key, item in existing.items():
        if key not in wanted:
            item.delete()


def notices_for_league(league) -> list[str]:
    """Texts of active notice items on ``league``'s checklist, in order."""
    checklist = checklist_for(league)
    if checklist is None:
        return []
    return [item.label for item in checklist.active_items() if item.kind == "notice"]


def _item_key(checklist, label: str) -> str:
    from django.utils.text import slugify

    base = (slugify(label).replace("-", "_") or "item")[:50]
    taken = set(checklist.items.values_list("key", flat=True))
    key, n = base, 2
    while key in taken:
        key, n = f"{base}_{n}", n + 1
    return key


ADDABLE_KINDS = (
    (ChecklistItem.Kind.BOOL, gettext_lazy("Yes / no")),
    (ChecklistItem.Kind.NUMBER, gettext_lazy("Number")),
    (ChecklistItem.Kind.NOTICE, gettext_lazy("Notice for the team")),
)


@transaction.atomic
def add_item(checklist, *, label, kind, unit="", limit=None, rule="") -> ChecklistItem:
    label = " ".join((label or "").split())
    if not label:
        raise ValueError(_("Enter the text of the item."))
    if kind not in {k for k, _ in ADDABLE_KINDS}:
        raise ValueError(_("Pick the kind of item."))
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
        raise ValueError(_("Enter the text of the item."))
    item.label = label[:200]
    item.active = active
    if item.kind != ChecklistItem.Kind.NOTICE:
        item.rule = (rule or "")[:200]
    if item.kind in (ChecklistItem.Kind.NUMBER, ChecklistItem.Kind.BATTERY):
        item.unit = (unit or "")[:16]
        item.limit = limit
    item.save()
    return item


def parse_limit(raw) -> float | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return float(Decimal(raw))
    except InvalidOperation:
        raise ValueError(_("A limit is a number.")) from None


def configures(staff, sport: str) -> bool:
    """Whether ``staff`` may configure inspections of ``sport``."""
    return bool(sports_holding(staff, (Cap.LEAGUE_CONFIGURE,), [sport]))


def can_change(checklist: ChecklistTemplate, staff) -> bool:
    """Changing or deleting a checklist needs the capability in its own sport and, once leagues
    use it, in every attached league too.

    Inactive points count too: archiving switches those points along with active ones.
    A Soccer point may use a Rescue checklist; Soccer rights alone still do not change it.
    """
    if not configures(staff, checklist.sport):
        return False
    leagues = League.objects.filter(inspection_points__checklist=checklist).distinct()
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
    from inspection.points import PointError, remove_point, set_checklist

    using = points_using(checklist)
    leagues = {point.league_id for point in using}
    replacement = None
    if replacement_id is not None:
        replacement = next(
            (c for c in replacement_choices(checklist) if c.pk == replacement_id), None
        )
        if replacement is None:
            raise PointError(_("Pick a checklist."))
    try:
        for point in using:
            if replacement is None:
                remove_point(point)
            else:
                set_checklist(point, replacement.pk)
    except ValidationError:
        raise PointError(_("Pick a checklist.")) from None
    archive_checklist(checklist)
    if replacement is not None:
        return len(leagues), replacement
    still = InspectionPoint.objects.filter(league_id__in=leagues, active=True)
    return len(leagues - set(still.values_list("league_id", flat=True))), None
