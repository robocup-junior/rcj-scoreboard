"""Ask the sport that owns a standings page for its printable tables."""

from collections.abc import Callable, Iterable

from core.models import League, Stage
from core.standings_pdf.render import Table

_providers: dict[str, Callable[..., Iterable[Table]]] = {}


def register(sport, provider):
    """Sports with printable standings register their adapter in AppConfig.ready()."""
    _providers[sport] = provider


def standings_tables(league: League, stage: Stage | None, caps, *, overall=False) -> list[Table]:
    """The league standings, one stage, or the staff-only Overall tab of Ranking."""
    provider = _providers.get(league.league_type)
    if not provider or (stage and stage.league_app != league.league_type):
        return []
    tables = provider(league, stage, caps, overall=overall)
    return [table for table in tables if table.rows]
