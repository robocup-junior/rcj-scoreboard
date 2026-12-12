"""The site library of scoring graphs (bundled) and the tournaments' copies of it.

A copy is a starting point: it gets the library row's graph once and keeps ``source`` pointing at
it. Editing either side never touches the other; "Update from library" is the way back. Overall
graphs have no library rows: they are built from a league's parts (``documents.graphs.overall``).
"""

import datetime

from django.db import transaction

from core.models import League
from core.rule_graph import check as graph_check
from core.rule_graph import dryrun
from core.web.library_copy import library_copy_name
from documents.graphs import bundled, overall
from documents.models import Document, RankingSettings, ScoringGraph

COPY_FIELDS = ("kind", "year", "notes", "definition")
NAME_MAX = ScoringGraph._meta.get_field("name").max_length


def bundled_names() -> list[str]:
    """The names the bundled graphs have: ``load_bundled`` and ``default_for`` find library rows
    by them, so a row a site admin makes must not take one."""
    return [e["name"] for e in bundled.LIBRARY]


def library_rows(kind: str | None = None):
    rows = ScoringGraph.objects.filter(tournament__isnull=True, archived=False)
    return rows.filter(kind=kind) if kind else rows


@transaction.atomic
def load_bundled(only: str = "") -> int:
    """Add or update the bundled graphs in the site library (matched by name). Returns how many
    rows were written (``only``: just the one named so). Tournament copies are never touched."""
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


def default_for(kind: str) -> ScoringGraph | None:
    """The library graph a document or an interview starts from when edited: the first bundled
    graph of its kind, loaded when that row is missing."""
    entry = next((e for e in bundled.LIBRARY if e["kind"] == kind), None)
    if entry is None:
        return None
    row = library_rows(kind).filter(name=entry["name"]).first()
    if row is None:
        load_bundled(only=entry["name"])
        row = library_rows(kind).filter(name=entry["name"]).first()
    return row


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


def copy_in_library(site: ScoringGraph) -> ScoringGraph:
    """A new site library row "Copy of <name>" with ``site``'s graph, linked to nothing: its name
    is never a bundled one, so loading the bundled graphs never touches it."""
    name = library_copy_name(library_rows().values_list("name", flat=True), site.name, NAME_MAX)
    return copy_one(site, None, name=name, link=False)


def copy_one(source: ScoringGraph, tournament, *, name: str = "", link=True) -> ScoringGraph:
    """An editable copy of ``source`` in ``tournament``; ``link`` keeps ``source`` as its origin."""
    fields = {f: getattr(source, f) for f in COPY_FIELDS}
    return ScoringGraph.objects.create(
        tournament=tournament,
        source=source if link else None,
        name=name or free_name(tournament, source.name),
        **fields,
    )


@transaction.atomic
def copy_to_tournament(site_rows, tournament) -> list[ScoringGraph]:
    return [copy_one(site, tournament) for site in site_rows]


def update_from_library(copy: ScoringGraph) -> None:
    """Reset ``copy`` to its library row's current graph (nothing is merged). An Overall copy has
    no library row: it is rebuilt from its league's parts."""
    if copy.kind == ScoringGraph.Kind.OVERALL:
        league = League.objects.get(ranking_settings__scoring_graph=copy)
        copy.definition = overall.default_graph(league)
    else:
        for f in COPY_FIELDS:
            setattr(copy, f, getattr(copy.source, f))
    copy.save()


def used_by(graph: ScoringGraph) -> list[str]:
    """Names of the documents, interviews and Ranking pages that score with ``graph`` (empty:
    free to delete)."""
    names = [f"{d.league.abbrev}: {d.name}" for d in graph.documents.select_related("league")]
    names += [f"{i.league.abbrev}: {i.name}" for i in graph.interviews.select_related("league")]
    names += [
        f"{s.league.abbrev}: Ranking" for s in graph.ranking_settings.select_related("league")
    ]
    return names


def league_ids_of(graph: ScoringGraph) -> set[int]:
    """The leagues whose scores ``graph`` decides: those of the documents and interviews that use it
    and of the Ranking pages. Editing it needs ``league.configure`` in all of them."""
    return {
        *graph.documents.values_list("league_id", flat=True),
        *graph.interviews.values_list("league_id", flat=True),
        *graph.ranking_settings.values_list("league_id", flat=True),
    }


@transaction.atomic
def ensure_copy(item) -> ScoringGraph:
    """The tournament's graph for a document, an interview or a league's Overall ranking: the one
    linked, else a new copy of the default library graph (an Overall one is built from the league's
    parts), linked."""
    if isinstance(item, League):
        settings, _ = RankingSettings.objects.get_or_create(league=item)
        if settings.scoring_graph_id:
            return settings.scoring_graph
        graph = ScoringGraph.objects.create(
            tournament=item.tournament,
            kind=ScoringGraph.Kind.OVERALL,
            year=datetime.date.today().year,
            name=free_name(item.tournament, f"{item.name} overall"[:NAME_MAX]),
            definition=overall.default_graph(item),
        )
        settings.scoring_graph = graph
        settings.save(update_fields=["scoring_graph"])
        return graph
    if item.scoring_graph_id:
        return item.scoring_graph
    kind = ScoringGraph.Kind.DOCUMENT if isinstance(item, Document) else ScoringGraph.Kind.INTERVIEW
    site = default_for(kind)
    graph = copy_one(site, item.league.tournament)
    item.scoring_graph = graph
    item.save(update_fields=["scoring_graph"])
    return graph
