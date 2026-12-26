"""Places 1 to 3 per league, only from a ranking the organizers have published."""

from rescue.publishing import public_overall
from soccer.results import place_overrides
from soccer.results.stage_ranking import FinalRanking, stage_ranking


def _soccer_places(league, todo_ctx) -> list:
    """The last stage's ranking with the published place changes: what visitors see. A stage
    added after publishing is not the final ranking until its matches are played, as on the
    public league page; Swiss rounds that were never paired do not count."""
    if league.final_ranking_published_at is None:
        return []
    stages = todo_ctx.stages_by_league.get(league.pk)
    if not stages:
        return []
    last = stages[-1]
    summary = todo_ctx.data["soccer"].summaries.get(last.pk)
    if summary is None or not summary.round_reported:
        return []
    last.league = league
    shown = place_overrides.shown_for(last, frozenset())
    ranking = place_overrides.apply_to_ranking(FinalRanking(rows=stage_ranking(last)), shown)
    return [(row.place, row.team.name) for row in ranking.rows if row.place]


def _rescue_places(league, todo_ctx) -> list:
    return [(row.rank, row.team.name) for row in public_overall(league) or () if row.rank]


_PLACES = {"soccer": _soccer_places, "rescue": _rescue_places}


def podiums(todo_ctx) -> list[dict]:
    """``[{"league", "places": [(place, team name)]}]``; a shared place shows each of its teams.
    A league without a published ranking is left out. Unpublished ones cost no query."""
    out = []
    for league in todo_ctx.leagues:
        places = (
            _PLACES[league.league_type](league, todo_ctx) if league.league_type in _PLACES else []
        )
        if best := [(place, team) for place, team in places if place <= 3]:
            out.append({"league": league, "places": best})
    return out
