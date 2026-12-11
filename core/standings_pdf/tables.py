"""Ask the sport that owns a standings page for its printable tables."""

from importlib import import_module

from core.models import League, Stage
from core.standings_pdf.render import Table

# As for core.setup.todo, only the sports with standings have a provider.
_PROVIDERS = {
    League.Type.SOCCER: "soccer.views.standings",
    League.Type.RESCUE: "rescue.views.ranking",
}


def standings_tables(league: League, stage: Stage | None, caps, *, overall=False) -> list[Table]:
    """The league standings, one stage, or the staff-only Overall tab of Ranking."""
    module = _PROVIDERS.get(league.league_type)
    if not module or (stage and stage.league_app != league.league_type):
        return []
    tables = import_module(module).pdf_tables(league, stage, caps, overall=overall)
    return [table for table in tables if table.rows]
