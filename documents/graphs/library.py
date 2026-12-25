"""The site library of scoring graphs (bundled) and the leagues' copies of it.

A library row is tagged with the catalog league it is for (``league_kind``). A league starts from the
row of its kind: the copy is the row's graph as it is, its roles and templates bound to the
league's real parts (``documents.graphs.adopt.bind``), kept in the league's ``RankingSettings`` with ``source`` pointing at
the row. Editing either side never touches the other; "Update from library" is the way back.
"""

import datetime

from django.db import transaction

from core.league_catalog import catalog_entry_for
from core.names import copied, free_name_in
from core.rule_graph.library import GraphLibrary
from documents.graphs import adopt, bundled
from documents.models import RankingSettings, ScoringGraph

NAME_MAX = ScoringGraph._meta.get_field("name").max_length


class ScoringGraphLibrary(GraphLibrary):
    model = ScoringGraph
    fields = ("league_kind", "year", "notes", "definition")
    noun, bundled_noun = "scoring graph", "graph"

    def bundled(self):
        return bundled.LIBRARY


LIBRARY = ScoringGraphLibrary()


def kind_of(league) -> str:
    """The catalog key the league's graph is tagged with (its sport when it has no catalog row)."""
    entry = catalog_entry_for(league)
    return entry.key if entry else league.league_type


def rows_for(league) -> list[ScoringGraph]:
    """The library graphs a league may start from: those of its catalog league. Empty when there is
    none: the league then starts from the empty graph."""
    return list(LIBRARY.rows().filter(league_kind=kind_of(league)).order_by("-year", "name"))


def _own_name(league) -> str:
    return f"{league.name} · scoring graph"[:NAME_MAX]


def start_row(league) -> ScoringGraph | None:
    """The library graph a league with no graph of its own would start from."""
    rows = rows_for(league)
    return rows[0] if rows else None


@transaction.atomic
def store_graph(league, definition, *, source=None) -> ScoringGraph:
    """Make ``definition`` the league's own graph (``source``: the library graph it came from),
    replacing (and deleting) the previous copy."""
    settings, _ = RankingSettings.objects.select_for_update().get_or_create(league=league)
    old = settings.scoring_graph
    if old is not None:
        settings.scoring_graph = None
        settings.save(update_fields=["scoring_graph"])
        if not old.ranking_settings.exists():
            old.delete()
    graph = ScoringGraph.objects.create(
        tournament=league.tournament,
        source=source,
        league_kind=kind_of(league),
        year=source.year if source else datetime.date.today().year,
        notes=source.notes if source else "",
        name=free_name_in(LIBRARY.rows(league.tournament), _own_name(league), copied),
        definition=definition,
    )
    settings.scoring_graph = graph
    settings.save(update_fields=["scoring_graph"])
    return graph


def copy_to_league(row: ScoringGraph, league) -> ScoringGraph:
    """The league's graph made from library ``row``: the row's graph as it is, its roles and
    templates bound to the league's parts (``adopt.bind``)."""
    return store_graph(league, adopt.bind(row.definition, league), source=row)


def _own(league) -> ScoringGraph | None:
    settings = RankingSettings.objects.filter(league=league).select_related("scoring_graph").first()
    return settings.scoring_graph if settings is not None else None


def ensure_graph(league) -> ScoringGraph:
    """The league's own graph; else it is made now: a copy of the first library graph of the
    league's kind (``copy_to_league``: only its roles and templates bound to the league's parts),
    or, when the library has none for that kind, the empty graph (only the Score node, nothing
    wired). A new league gets it when it is added (``documents.apps``) and a league's editor makes
    it before a Save. Nothing is loaded into an empty library."""
    if (own := _own(league)) is not None:
        return own
    if (row := start_row(league)) is not None:
        return copy_to_league(row, league)
    return store_graph(league, bundled.empty_graph(_own_name(league)))


def read_graph(league) -> ScoringGraph:
    """The graph a page reads for ``league``. A league from before graphs came with the league gets
    its graph now when the library has one for its kind, so it keeps that graph. It gets none
    stored when the library has none (the library may simply not be loaded yet: a stored empty graph
    would outlive the loading) and none in an archived tournament, which a read never writes to:
    the page then reads the same graph unsaved."""
    if (own := _own(league)) is not None:
        return own
    row = start_row(league)
    if row is not None and not league.tournament.is_archived:
        return copy_to_league(row, league)
    return ScoringGraph(
        tournament=league.tournament,
        source=row,
        league_kind=kind_of(league),
        name=_own_name(league),
        definition=adopt.bind(row.definition, league)
        if row
        else bundled.empty_graph(_own_name(league)),
    )


def update_from_library(league) -> ScoringGraph:
    """Reset the league's graph to the current definition of the library graph it came from.
    The graph is the library graph as it is, only its roles and templates bound to the league's
    parts (``adopt.bind``); nothing the library graph lacks is added. Raises ``ValueError`` when it
    came from no library graph."""
    own = _own(league)
    row = own.source if own else None
    if row is None:
        raise ValueError("This graph was not made from a library graph.")
    return copy_to_league(row, league)
