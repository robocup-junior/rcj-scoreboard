"""Changing a league's inspection points (INS-B): the commands the Inspection settings page
sends, with the checks that belong to them.

A league has a ``LeagueInspection`` exactly while it has an active point: adding the first
point makes the setup, removing the last one takes it away (robots and results stay, as when
inspection was switched off before). Every write is an ordinary model save or delete, so it
reaches the audit log.
"""

from __future__ import annotations

from itertools import groupby
from operator import attrgetter

from django.db import transaction
from django.db.models import Max

from core.league_catalog import catalog_entry_for
from core.models import League
from inspection.models import (
    ChecklistItem,
    ChecklistTemplate,
    Inspection,
    InspectionPoint,
    LeagueInspection,
)
from inspection.sports import defaults_for

NAME_MAX = InspectionPoint._meta.get_field("name").max_length


class PointError(Exception):
    """A refused command; the text is what the page says."""


def is_inspectable(league) -> bool:
    return bool(LeagueInspection.category_choices_for_league_type(league.league_type))


def records_of(point: InspectionPoint) -> int:
    """How many inspections were recorded at ``point``."""
    return Inspection.objects.filter(point=point).count()


def default_robots_per_team(league) -> int:
    """Robots per team a profile made now starts with: the sport's number when it fixes one,
    else the catalog's for this league, else the sport's default."""
    defaults = defaults_for(league.league_type)
    if defaults.robots_fixed:
        return defaults.robots_per_team
    entry = catalog_entry_for(league)
    if entry is not None and entry.robots_per_team:
        return entry.robots_per_team
    return defaults.robots_per_team


def clean_robots(raw) -> int:
    try:
        number = int(str(raw).strip())
    except TypeError, ValueError:
        raise PointError("1 to 10 robots.") from None
    if not 1 <= number <= LeagueInspection.MAX_ROBOTS_PER_TEAM:
        raise PointError("1 to 10 robots.")
    return number


def checklist_choices(tournament, league) -> list[ChecklistTemplate]:
    """The checklists a point of ``league`` can use: every live checklist of the tournament, of
    every sport. The league's own sport comes first, with the league's own kind on top (the
    checklists seeded from the rulebook checklist of the league's catalog entry,
    ``template_key``, which copies keep), then the rest of its sport; then the other sports by
    name. Each part by name. Each carries ``current_number`` (its latest version number, or
    ``None`` while nothing was recorded)."""
    entry = catalog_entry_for(league)
    own = entry.inspection_category if entry is not None else ""
    sport_names = dict(League.Type.choices)
    choices = (
        ChecklistTemplate.objects.filter(tournament=tournament, archived=False)
        .annotate(current_number=Max("versions__number"))
        .order_by("name", "pk")
    )

    def part(checklist):
        if checklist.sport != league.league_type:
            return (1, sport_names.get(checklist.sport, checklist.sport).casefold(), False)
        return (0, "", not (own and checklist.template_key == own))

    # A stable sort: within each part the order stays by name.
    return sorted(choices, key=part)


def checklist_menu(tournament, league) -> list[tuple[str, list[tuple[int, str]]]]:
    """``checklist_choices`` as the grouped choices of the point's pick list: one group per
    sport, in the same order."""
    sport_names = dict(League.Type.choices)
    return [
        (sport_names.get(sport, sport), [(c.pk, checklist_label(c)) for c in rows])
        for sport, rows in groupby(checklist_choices(tournament, league), key=attrgetter("sport"))
    ]


def default_checklist(tournament, league) -> int | None:
    """The checklist the add row starts on: the league's own "<League> checklist", else the
    first checklist copied from the rulebook checklist of the league's catalog entry; ``None``
    when neither exists (the host picks)."""
    own = ChecklistTemplate.objects.filter(
        tournament=tournament, name=f"{league.name} checklist", archived=False
    ).first()
    if own is not None:
        return own.pk
    entry = catalog_entry_for(league)
    if entry is None or not entry.inspection_category:
        return None
    return (
        ChecklistTemplate.objects.filter(
            tournament=tournament, template_key=entry.inspection_category, archived=False
        )
        .order_by("pk")
        .values_list("pk", flat=True)
        .first()
    )


def checklist_label(checklist: ChecklistTemplate) -> str:
    number = getattr(checklist, "current_number", None)
    return f"{checklist.name} (v{number})" if number else checklist.name


def users_of(checklist_ids, tournament) -> dict[int, list[str]]:
    """``{checklist id: [league abbreviations using it]}`` through active points."""
    out: dict[int, list[str]] = {}
    for cid, abbrev in (
        InspectionPoint.objects.filter(
            league__tournament=tournament, active=True, checklist_id__in=checklist_ids
        )
        .order_by("league__order", "league__name")
        .values_list("checklist_id", "league__abbrev")
    ):
        if abbrev not in out.setdefault(cid, []):
            out[cid].append(abbrev)
    return out


def compare_choice_label(checklist: ChecklistTemplate, uses: dict[int, str]) -> str:
    """A checklist as the comparison's dropdown names it, with where and when it is used."""
    if checklist.pk in uses:
        return f"{checklist.name} · used in {uses[checklist.pk]}"
    return f"{checklist.name} · not used"


def checklist_uses(tournament) -> dict[int, str]:
    """``{checklist id: "<League> (<when>), <League> (<when>)"}`` through active points, in
    league order; ``<when>`` is the point's moment as the Inspection setup page shows it."""
    uses: dict[int, dict[int, tuple[str, list[str]]]] = {}
    for point in (
        InspectionPoint.objects.filter(
            league__tournament=tournament, active=True, checklist__isnull=False
        )
        .select_related("league")
        .order_by("league__order", "league__name", "order", "pk")
    ):
        _, whens = uses.setdefault(point.checklist_id, {}).setdefault(
            point.league_id, (point.league.name, [])
        )
        if point.get_moment_display() not in whens:
            whens.append(point.get_moment_display())
    return {
        cid: ", ".join(f"{name} ({', '.join(whens)})" for name, whens in leagues.values())
        for cid, leagues in uses.items()
    }


def _clean_name(league, name: str, *, exclude=None) -> str:
    name = " ".join((name or "").split())
    if not name:
        raise PointError("Give the point a name.")
    if len(name) > NAME_MAX:
        raise PointError(f"A point name is at most {NAME_MAX} characters.")
    taken = InspectionPoint.objects.filter(league=league, active=True, name__iexact=name)
    if exclude is not None:
        taken = taken.exclude(pk=exclude.pk)
    if taken.exists():
        raise PointError(f"{league.abbrev} already has a point called {name}.")
    return name


def _checklist(league, checklist_id) -> ChecklistTemplate:
    """A live checklist of the league's tournament (of any sport, as the menu offers them),
    else ``PointError``."""
    try:
        return ChecklistTemplate.objects.get(
            pk=int(checklist_id), tournament_id=league.tournament_id, archived=False
        )
    except TypeError, ValueError, ChecklistTemplate.DoesNotExist:
        raise PointError("Pick a checklist.") from None


@transaction.atomic
def add_point(league, *, name, moment, checklist_id) -> InspectionPoint:
    if not is_inspectable(league):
        raise PointError("This kind of league has no inspection.")
    if moment not in InspectionPoint.Moment.values:
        raise PointError("Pick when the point is asked.")
    name = _clean_name(league, name)
    checklist = _checklist(league, checklist_id)
    if not LeagueInspection.objects.filter(league=league).exists():
        LeagueInspection.objects.create(
            league=league,
            robots_per_team=default_robots_per_team(league),
            on_missing=defaults_for(league.league_type).on_missing,
        )
    last = InspectionPoint.objects.filter(league=league).aggregate(last=Max("order"))["last"]
    point = InspectionPoint(
        league=league,
        name=name,
        moment=moment,
        checklist=checklist,
        order=0 if last is None else last + 1,
    )
    point.full_clean(exclude=["order"])
    point.save()
    return point


@transaction.atomic
def set_checklist(point: InspectionPoint, checklist_id) -> InspectionPoint:
    point.checklist = _checklist(point.league, checklist_id)
    point.full_clean(exclude=["order"])
    point.save(update_fields=["checklist"])
    return point


def checklist_items(checklist_ids) -> dict[int, list[ChecklistItem]]:
    """The active items of each checklist in ``checklist_ids``, in checklist order."""
    items_of: dict[int, list[ChecklistItem]] = {}
    for item in ChecklistItem.objects.filter(checklist_id__in=checklist_ids, active=True).order_by(
        "position", "pk"
    ):
        items_of.setdefault(item.checklist_id, []).append(item)
    return items_of


def league_items(league_points, items_of, switched_off) -> list[dict]:
    """The rows of a league's "Checklist items" list (IN-034): each active item of its points'
    checklists once by key, in point then checklist order, ``off`` when the league switched it
    off. A switched-off key no checklist has any more stays listed, so it can be switched on."""
    rows, seen = [], set()
    for point in league_points:
        for item in items_of.get(point.checklist_id, ()):
            if item.key not in seen:
                seen.add(item.key)
                rows.append(
                    {
                        "key": item.key,
                        "label": item.label,
                        "rule": item.rule,
                        "off": item.key in switched_off,
                    }
                )
    rows += [
        {"key": key, "label": key, "rule": "", "off": True}
        for key in switched_off
        if key not in seen
    ]
    return rows


def switch_item(profile: LeagueInspection, key: str, *, off: bool) -> None:
    """Switch the item ``key`` off, or on again, for the profile's league: one save of the
    league's list, so the change reaches the audit log."""
    keys = [k for k in profile.switched_off if k != key] + ([key] if off else [])
    if keys != profile.switched_off:
        profile.switched_off = keys
        profile.save(update_fields=["switched_off"])


@transaction.atomic
def remove_point(point: InspectionPoint) -> str:
    """Delete ``point``; with records it is switched off instead (they keep their point).
    Returns ``"deleted"`` or ``"switched_off"``. The league's profile goes with its last
    active point."""
    league = point.league
    if records_of(point):
        point.active = False
        point.save(update_fields=["active"])
        outcome = "switched_off"
    else:
        point.delete()
        outcome = "deleted"
    profile = LeagueInspection.objects.filter(league=league).first()
    if (
        profile is not None
        and not InspectionPoint.objects.filter(league=league, active=True).exists()
    ):
        profile.delete()
    return outcome
