"""The site library of scoring graphs (bundled) and the leagues' copies of it.

A library row is tagged with the catalog league it is for (``league_kind``). A league starts from the
row of its kind: the copy is the row's graph adopted to the league's real parts
(``documents.graphs.adopt``), kept in the league's ``RankingSettings`` with ``source`` pointing at
the row. Editing either side never touches the other; "Update from library" is the way back.
"""

import datetime

from django.db import transaction

from core.league_catalog import catalog_entry_for
from core.rule_graph import check as graph_check
from core.rule_graph import dryrun
from core.web.library_copy import library_copy_name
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


def kind_of(league) -> str:
    """The catalog key the league's graph is tagged with (its sport when it has no catalog row)."""
    entry = catalog_entry_for(league)
    return entry.key if entry else league.league_type


def rows_for(league) -> list[ScoringGraph]:
    """The library graphs a league may start from: those of its catalog league. Empty when there is
    none: the league then starts from the bundled graph of its sport."""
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


class UnusableGraph(ValueError):
    """A graph that fails the check once adopted to a league; the message is its first problem."""


def _adopted(definition, league) -> dict:
    """``definition`` adopted to the league's parts, or ``UnusableGraph`` when the result has errors
    (a library graph written for parts the league lacks)."""
    graph = adopt.adopt(definition, league)
    if found := graph_check.errors(graph_check.check(graph)):
        raise UnusableGraph(found[0].message)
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
    """The league's graph made from library ``row``, adopted to the league's parts. Raises
    ``UnusableGraph`` (nothing stored) when the adopted graph has errors."""
    return store_graph(league, _adopted(row.definition, league), source=row)


def ensure_graph(league) -> ScoringGraph:
    """The league's own graph; else a copy of the first library graph of its kind that can score
    the league (the bundled library is loaded when it is empty), else one of the bundled graph of
    its sport."""
    settings = RankingSettings.objects.filter(league=league).select_related("scoring_graph").first()
    if settings is not None and settings.scoring_graph_id:
        return settings.scoring_graph
    if not library_rows().exists():
        load_bundled()
    if (row := start_row(league)) is not None:
        try:
            return copy_to_league(row, league)
        except UnusableGraph:
            pass
    return store_graph(league, adopt.adopt(bundled.default_definition(league), league))


def update_from_library(league) -> ScoringGraph:
    """Reset the league's graph to the current definition of the library graph it came from (or
    would start from). Raises ``UnusableGraph`` (nothing changed) when that cannot score the
    league, ``ValueError`` when there is no library graph."""
    settings = RankingSettings.objects.filter(league=league).select_related("scoring_graph").first()
    own = settings.scoring_graph if settings else None
    row = own.source if own and own.source_id else start_row(league)
    if row is None:
        raise ValueError("There is no library graph to update from.")
    return copy_to_league(row, league)


def copy_in_library(site: ScoringGraph) -> ScoringGraph:
    """A new site library row "Copy of <name>" with ``site``'s graph, linked to nothing: its name
    is never a bundled one, so loading the bundled graphs never touches it."""
    name = library_copy_name(library_rows().values_list("name", flat=True), site.name, NAME_MAX)
    fields = {f: getattr(site, f) for f in COPY_FIELDS}
    return ScoringGraph.objects.create(name=name, **fields)
