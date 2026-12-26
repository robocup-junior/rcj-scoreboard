"""Places 1 to 3 per league, only from a ranking the organizers have published."""

from core.models import Stage
from rescue.publishing import public_overall
from soccer.results import place_overrides
from soccer.results.stage_ranking import FinalRanking, stage_ranking


def _soccer_places(league) -> list:
    """The last stage's ranking with the published place changes: what visitors see."""
    if league.final_ranking_published_at is None:
        return []
    last = Stage.objects.filter(league=league).select_related("league").order_by("-order").first()
    if last is None:
        return []
    shown = place_overrides.shown_for(last, frozenset())
    ranking = place_overrides.apply_to_ranking(FinalRanking(rows=stage_ranking(last)), shown)
    return [(row.place, row.team.name) for row in ranking.rows if row.place]


def _rescue_places(league) -> list:
    return [(row.rank, row.team.name) for row in public_overall(league) or () if row.rank]


_PLACES = {"soccer": _soccer_places, "rescue": _rescue_places}


def podiums(leagues) -> list[dict]:
    """``[{"league", "places": [(place, team name)]}]``; a shared place shows each of its teams.
    A league without a published ranking is left out. Unpublished ones cost no query."""
    out = []
    for league in leagues:
        places = _PLACES.get(league.league_type, lambda _: [])(league)
        if best := [(place, team) for place, team in places if place <= 3]:
            out.append({"league": league, "places": best})
    return out
