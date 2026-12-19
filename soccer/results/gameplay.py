"""A Soccer league's gameplay places, the input of the Overall graph's gameplay part."""

from core.models import League, Stage
from core.stage_summary import fixture_summaries
from soccer.models import SOCCER_LEAGUE_APP
from soccer.results.stage_ranking import stage_ranking


def gameplay_places(league: League) -> dict[int, int]:
    """``{team_id: place}`` of the league's gameplay, from its last stage.

    The one seam to the league's final ranking (#373, shared places from #432): the final
    ranking of the last finished stage (``soccer.results.stage_ranking.stage_ranking``). Teams without a
    place (nothing finished yet) are left out and score no gameplay points."""
    # Completion is derived from the results (no stored status): every round generated and
    # every non-bye match closed (``core.stage_summary``).
    candidates = list(
        Stage.objects.filter(league=league, league_app=SOCCER_LEAGUE_APP).order_by("-order")
    )
    summaries = fixture_summaries(candidates, with_changes=False)
    stages = [
        stage for stage in candidates if stage.pk in summaries and summaries[stage.pk].is_complete
    ][:1]
    if not stages:
        return {}
    stage = stages[0]
    return {row.team.pk: row.place for row in stage_ranking(stage) if row.place is not None}
