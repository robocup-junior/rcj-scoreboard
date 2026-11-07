"""Set up a soccer league from its catalog row (#221 picker, #379 catalog)."""

from core.league_catalog import CatalogLeague
from soccer.inspection_checklists import seed_league_checklist
from soccer.inspection_points import add_point
from soccer.models import InspectionChecklist, InspectionPoint, LeagueInspectionProfile


def provision_catalog_league(league, entry: CatalogLeague) -> LeagueInspectionProfile | None:
    """Give a league created from ``entry`` its inspection: its own checklist, copied from the
    rulebook checklist of the catalog's inspection category, and one point "Before each match"
    that uses it (robots per team from the catalog). A host can change the checklist, add points
    and amend the checklist on the Inspection page. Leagues without an inspection category get
    nothing (Rescue leagues start with no point). Call it inside the caller's transaction.
    """
    if not entry.inspection_category:
        return None
    name = f"{league.name} checklist"
    checklist = InspectionChecklist.objects.filter(
        tournament_id=league.tournament_id, name=name, archived=False
    ).first() or seed_league_checklist(league, entry.inspection_category)
    add_point(
        league,
        name="Before each match",
        moment=InspectionPoint.Moment.BEFORE_EACH_MATCH,
        checklist_id=checklist.pk,
    )
    return LeagueInspectionProfile.objects.get(league=league)
