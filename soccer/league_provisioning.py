"""Set up a soccer league from its catalog row (#221 picker, #379 catalog)."""

from core.league_catalog import CatalogLeague
from inspection.checklists import seed_league_checklist
from inspection.models import ChecklistTemplate, InspectionPoint, LeagueInspection
from inspection.points import add_point


def provision_catalog_league(league, entry: CatalogLeague) -> LeagueInspection | None:
    """Give a league created from ``entry`` its inspection: its own checklist, copied from the
    rulebook checklist of the catalog's inspection category, and one point "Before each match"
    that uses it (robots per team from the catalog). A host can change the checklist, add points
    and amend the checklist on the Inspection page. Leagues without an inspection category get
    nothing (Rescue leagues start with no point). Call it inside the caller's transaction.
    """
    if not entry.inspection_category:
        return None
    name = f"{league.name} checklist"
    checklist = ChecklistTemplate.objects.filter(
        tournament_id=league.tournament_id, name=name, archived=False
    ).first() or seed_league_checklist(league, entry.inspection_category)
    add_point(
        league,
        name="Before each match",  # not translated
        moment=InspectionPoint.Moment.BEFORE_EACH,
        checklist_id=checklist.pk,
    )
    return LeagueInspection.objects.get(league=league)
