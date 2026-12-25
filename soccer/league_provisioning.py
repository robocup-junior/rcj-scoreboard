"""Set up a soccer league from its catalog row."""

from core.league_catalog import CatalogLeague
from inspection.checklists import ensure_league_checklist
from inspection.models import InspectionPoint
from inspection.points import add_point


def provision_catalog_league(league, *, entry: CatalogLeague | None, subleague) -> None:
    """Give a league created from ``entry`` its inspection: its own checklist, copied from the
    rulebook checklist of the catalog's inspection category, and one point "Before each match"
    that uses it (robots per team from the catalog). A host can change the checklist, add points
    and amend the checklist on the Inspection page. A league without an entry or an inspection
    category gets nothing. Call it inside the caller's transaction.
    """
    if entry is None or not entry.inspection_category:
        return
    checklist = ensure_league_checklist(league, entry.inspection_category)
    add_point(
        league,
        name="Before each match",
        moment=InspectionPoint.Moment.BEFORE_EACH,
        checklist_id=checklist.pk,
    )
