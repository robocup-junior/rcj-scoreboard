"""The site library of scoring graphs (bundled) and the leagues' copies of it.

A library row is tagged with the catalog league it is for (``league_kind``). A league starts from the
row of its kind: the copy is the row's graph as it is, its roles and templates bound to the
league's real parts (``documents.graphs.adopt.bind``), kept in the league's ``RankingSettings`` with ``source`` pointing at
the row. Editing either side never touches the other; "Update from library" is the way back.
"""

import datetime

from django.db import transaction

from core.league_catalog import catalog_entry_for
from core.rule_graph import check as graph_check
from core.rule_graph import dryrun
from core.web.library_copy import library_copy_name, unlink_and_delete
from documents.graphs import adopt, bundled
from documents.models import RankingSettings, ScoringGraph

COPY_FIELDS = ("league_kind", "year", "notes", "definition")
NAME_MAX = ScoringGraph._meta.get_field("name").max_length


def bundled_names() -> list[str]:
    """The names the bundled graphs have: ``load_bundled`` finds library rows by them, so a row a
    site admin makes must not take one."""
    return [e["name"] for e in bundled.LIBRARY]


def library_rows():
    return ScoringGraph.objects.filter(tournament__isnull=True, archived=False)


@transaction.atomic
def load_bundled(only: str = "") -> int:
    """Add or update the bundled graphs in the site library (matched by name). Returns how many
    rows were written (``only``: just the one named so). Leagues' copies are never touched."""
    written = 0
    for entry in bundled.LIBRARY:
        if only and entry["name"] != only:
            continue
        definition = entry["definition"]
        found = graph_check.errors([*graph_check.check(definition), *dryrun.problems(definition)])
        if found:
            raise ValueError(f"{entry['name']}: {found[0].message}")
        fields = {f: entry[f] for f in COPY_FIELDS}
        row = library_rows().filter(name=entry["name"]).first()
        if row is None:
            ScoringGraph.objects.create(name=entry["name"], **fields)
            written += 1
        elif any(getattr(row, f) != v for f, v in fields.items()):
            for f, v in fields.items():
                setattr(row, f, v)
            row.save()
            written += 1
    return written


def delete_row(row: ScoringGraph) -> int:
    """Delete a library graph; tournament copies lose only their link."""
    return unlink_and_delete(row)


def kind_of(league) -> str:
    """The catalog key the league's graph is tagged with (its sport when it has no catalog row)."""
    entry = catalog_entry_for(league)
    return entry.key if entry else league.league_type


def rows_for(league) -> list[ScoringGraph]:
    """The library graphs a league may start from: those of its catalog league. Empty when there is
    none: the league then starts from the empty graph."""
    return list(library_rows().filter(league_kind=kind_of(league)).order_by("-year", "name"))


def free_name(tournament, name: str) -> str:
    taken = set(
        ScoringGraph.objects.filter(tournament=tournament, archived=False).values_list(
            "name", flat=True
        )
    )
    candidate, n = name, 1
    while candidate in taken:
        n += 1
        suffix = " (copy)" if n == 2 else f" (copy {n - 1})"
        candidate = name[: NAME_MAX - len(suffix)] + suffix
    return candidate


def _own_name(league) -> str:
    return f"{league.name} · scoring graph"[:NAME_MAX]


@transaction.atomic
def _store(league, definition, *, source, year, notes) -> ScoringGraph:
    """Make ``definition`` the league's own graph, replacing (and deleting) the previous copy."""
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
        year=year,
        notes=notes,
        name=free_name(league.tournament, _own_name(league)),
        definition=definition,
    )
    settings.scoring_graph = graph
    settings.save(update_fields=["scoring_graph"])
    return graph


def start_row(league) -> ScoringGraph | None:
    """The library graph a league with no graph of its own would start from."""
    rows = rows_for(league)
    return rows[0] if rows else None


def store_graph(league, definition, *, source=None) -> ScoringGraph:
    """Make ``definition`` the league's own graph (``source``: the library graph it came from)."""
    return _store(
        league,
        definition,
        source=source,
        year=source.year if source else datetime.date.today().year,
        notes=source.notes if source else "",
    )


def copy_to_league(row: ScoringGraph, league) -> ScoringGraph:
    """The league's graph made from library ``row``: the row's graph as it is, its roles and
    templates bound to the league's parts (``adopt.bind``)."""
    return store_graph(league, adopt.bind(row.definition, league), source=row)


def _own(league) -> ScoringGraph | None:
    settings = (
        RankingSettings.objects.filter(league=league)
        .select_related("scoring_graph__source")
        .first()
    )
    return settings.scoring_graph if settings is not None else None


def stored_graphs(leagues) -> dict[int, ScoringGraph]:
    """``{league id: its stored graph}`` with each graph's ``source``, in one query. A league
    without a stored graph is left out and nothing is written (the to-do list reads this)."""
    leagues = list(leagues)
    if not leagues:
        return {}
    return {
        s.league_id: s.scoring_graph
        for s in RankingSettings.objects.filter(league__in=leagues).select_related(
            "scoring_graph__source"
        )
        if s.scoring_graph_id is not None
    }


def read_graphs(leagues) -> dict[int, ScoringGraph]:
    """Batched ``read_graph`` for ``leagues``: fetches existing graphs with their ``source``
    in one query, falling back to ``read_graph`` only for leagues without one yet."""
    league_list = list(leagues)
    existing = stored_graphs(league_list)
    return {
        league.pk: existing[league.pk] if league.pk in existing else read_graph(league)
        for league in league_list
    }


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
    settings = RankingSettings.objects.filter(league=league).select_related("scoring_graph").first()
    own = settings.scoring_graph if settings else None
    row = own.source if own and own.source_id else None
    if row is None:
        raise ValueError("This graph was not made from a library graph.")
    return copy_to_league(row, league)


def copy_in_library(site: ScoringGraph) -> ScoringGraph:
    """A new site library row "Copy of <name>" with ``site``'s graph, linked to nothing: its name
    is never a bundled one, so loading the bundled graphs never touches it."""
    name = library_copy_name(library_rows().values_list("name", flat=True), site.name, NAME_MAX)
    fields = {f: getattr(site, f) for f in COPY_FIELDS}
    return ScoringGraph.objects.create(name=name, **fields)
