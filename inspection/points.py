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
from django.utils.translation import gettext as _

from core.league_catalog import catalog_entry_for
from core.models import League
from inspection.models import (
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
        raise PointError(_("1 to 10 robots.")) from None
    if not 1 <= number <= LeagueInspection.MAX_ROBOTS_PER_TEAM:
        raise PointError(_("1 to 10 robots."))
    return number


def checklist_choices(tournament, league, *, checklists=None) -> list[ChecklistTemplate]:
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
        checklists
        if checklists is not None
        else ChecklistTemplate.objects.filter(tournament=tournament, archived=False)
        .annotate(current_number=Max("versions__number"))
        .order_by("name", "pk")
    )

    def part(checklist):
        if checklist.sport != league.league_type:
            return (1, sport_names.get(checklist.sport, checklist.sport).casefold(), False)
        return (0, "", not (own and checklist.template_key == own))

    # A stable sort: within each part the order stays by name.
    return sorted(choices, key=part)


def checklist_menu(
    tournament, league, *, checklists=None
) -> list[tuple[str, list[tuple[int, str]]]]:
    """``checklist_choices`` as the grouped choices of the point's pick list: one group per
    sport, in the same order."""
    sport_names = dict(League.Type.choices)
    return [
        (sport_names.get(sport, sport), [(c.pk, checklist_label(c)) for c in rows])
        for sport, rows in groupby(
            checklist_choices(tournament, league, checklists=checklists), key=attrgetter("sport")
        )
    ]


def default_checklist(tournament, league, *, checklists=None) -> int | None:
    """The checklist the add row starts on: the league's own "<League> checklist", else the
    first checklist copied from the rulebook checklist of the league's catalog entry; ``None``
    when neither exists (the host picks)."""
    own_name = f"{league.name} checklist"
    entry = catalog_entry_for(league)
    category = entry.inspection_category if entry is not None else ""
    if checklists is not None:
        own = next((c for c in checklists if c.name == own_name), None)
        if own is not None:
            return own.pk
        if not category:
            return None
        matches = [c.pk for c in checklists if c.template_key == category]
        return min(matches) if matches else None
    own = ChecklistTemplate.objects.filter(
        tournament=tournament, name=own_name, archived=False
    ).first()
    if own is not None:
        return own.pk
    if not category:
        return None
    return (
        ChecklistTemplate.objects.filter(
            tournament=tournament, template_key=category, archived=False
        )
        .order_by("pk")
        .values_list("pk", flat=True)
        .first()
    )


def sport_warning(league, checklist: ChecklistTemplate | None) -> str:
    """What the Setup tab says before a point of ``league`` saves a checklist of another sport,
    e.g. "Line rules is a Rescue checklist. SIR is a Soccer league."; "" for its own sport."""
    if checklist is None or checklist.sport == league.league_type:
        return ""
    return _("%(checklist)s is a %(sport)s checklist. %(league)s is a %(league_sport)s league.") % {
        "checklist": checklist.name,
        "sport": checklist.get_sport_display(),
        "league": league.abbrev,
        "league_sport": league.get_league_type_display(),
    }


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
        return _("%(checklist)s · used in %(uses)s") % {
            "checklist": checklist.name,
            "uses": uses[checklist.pk],
        }
    return _("%(checklist)s · not used") % {"checklist": checklist.name}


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
        _name, whens = uses.setdefault(point.checklist_id, {}).setdefault(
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
        raise PointError(_("Give the point a name."))
    if len(name) > NAME_MAX:
        raise PointError(_("A point name is at most %(max)s characters.") % {"max": NAME_MAX})
    taken = InspectionPoint.objects.filter(league=league, active=True, name__iexact=name)
    if exclude is not None:
        taken = taken.exclude(pk=exclude.pk)
    if taken.exists():
        raise PointError(
            _("%(league)s already has a point called %(name)s.")
            % {"league": league.abbrev, "name": name}
        )
    return name


def _checklist(league, checklist_id) -> ChecklistTemplate:
    """A live checklist of the league's tournament (of any sport, as the menu offers them),
    else ``PointError``."""
    try:
        return ChecklistTemplate.objects.get(
            pk=int(checklist_id), tournament_id=league.tournament_id, archived=False
        )
    except TypeError, ValueError, ChecklistTemplate.DoesNotExist:
        raise PointError(_("Pick a checklist.")) from None


@transaction.atomic
def add_point(league, *, name, moment, checklist_id) -> InspectionPoint:
    if not is_inspectable(league):
        raise PointError(_("This kind of league has no inspection."))
    if moment not in InspectionPoint.Moment.values:
        raise PointError(_("Pick when the point is asked."))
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
