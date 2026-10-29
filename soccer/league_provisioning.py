"""Set up a soccer league from its catalog row (#221 picker, #379 catalog)."""

from core.league_catalog import CatalogLeague
from soccer.models import LeagueInspectionProfile


def provision_catalog_league(league, entry: CatalogLeague) -> LeagueInspectionProfile | None:
    """Give a league created from ``entry`` its inspection profile.

    The profile's category picks the standard rulebook checklist (``soccer.inspection_criteria``),
    so the checklist is pre-selected for the league; a host can still switch the category on the
    league's inspection page and amend the items. Leagues without an inspection category get no
    profile. Call it inside the caller's transaction.
    """
    if not entry.inspection_category:
        return None
    profile = LeagueInspectionProfile(league=league, category=entry.inspection_category)
    if entry.robots_per_team is not None:
        profile.robots_per_team = entry.robots_per_team
    profile.full_clean()
    profile.save()
    return profile
