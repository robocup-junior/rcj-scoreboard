"""Helpers shared between tests: a counting document with scored reviews."""

from django.utils import timezone

from documents.tests.factories import (
    DocumentFactory,
    ReviewAssignmentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
)
from tests.helpers import change


def _scored_document(league, name, scores_by_team, *, counts=True, **fields):
    """A counting document with one 0-10 question; ``scores_by_team`` is ``{team: rating}``, one
    reviewer scoring every team."""
    fields.setdefault("requirement", "required")
    document = DocumentFactory(league=league, name=name, counts_toward_ranking=counts, **fields)
    block = ReviewBlockFactory(document=document, weight=1)
    question = ReviewQuestionFactory(review_block=block, scale_least=0, scale_most=10)
    reviewer = ReviewerFactory(league=league)
    ReviewAssignmentFactory(review_block=block, reviewer=reviewer)
    for team, rating in scores_by_team.items():
        ReviewFactory(
            submission=SubmissionFactory(team=team, document=document, submitted_at=timezone.now()),
            reviewer=reviewer.user,
            scores={str(question.id): rating},
            submitted_at=timezone.now(),
        )
    return document


def give_empty_graph(league):
    """The league's graph is the empty one: only the Score node, nothing wired (its score is
    undefined)."""
    from documents.graphs import bundled
    from documents.models import RankingSettings

    graph = RankingSettings.objects.get(league=league).scoring_graph
    change(graph, definition=bundled.empty_graph("Empty"))
    return graph


def fit_graph(league):
    """Store the league's graph without its unlinked document nodes and what only they feed (what a
    host does by deleting the nodes), so the documents' Mean has only the league's own documents."""
    from core.rule_graph import check
    from documents.graphs import overall, templates
    from documents.graphs.parts import parts_of
    from documents.models import RankingSettings

    graph = overall.graph_of(league)
    documents = {
        n["id"]
        for n in graph["nodes"]
        if n["type"] == "assessed" and str(n["settings"].get("part", "")).startswith("document")
    }
    gone = {
        n
        for p in templates.unlinked_problems(graph, league, parts_of(league))
        for n in p.nodes
        if n in documents
    }
    while True:
        more = {
            n["id"]
            for n in graph["nodes"]
            if n["id"] not in gone
            and n["type"] not in ("result", "weighted")
            and (feeds := [k for k in graph["links"] if k["to"]["node"] == n["id"]])
            and all(k["from"]["node"] in gone for k in feeds)
        }
        if not more:
            break
        gone |= more
    dead_ports = {
        (k["to"]["node"], k["to"]["port"]) for k in graph["links"] if k["from"]["node"] in gone
    }
    for node in graph["nodes"]:
        if node["type"] == "weighted":
            node["settings"]["entries"] = [
                e
                for e in node["settings"]["entries"]
                if (node["id"], f"in.{e['key']}") not in dead_ports
            ]
    graph["nodes"] = [n for n in graph["nodes"] if n["id"] not in gone]
    graph["links"] = [k for k in graph["links"] if not {k["from"]["node"], k["to"]["node"]} & gone]
    assert check.errors(check.check(graph)) == []
    row = RankingSettings.objects.get(league=league).scoring_graph
    change(row, definition=graph)
    return graph
