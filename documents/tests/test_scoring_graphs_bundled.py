"""The bundled scoring graphs: each library row loads and passes the check and the dry run, and the
chains and totals give hand-computed scores. The numbers are by hand, not from the old formulas."""

from fractions import Fraction

import pytest

from core.rule_graph import check, dryrun, model
from core.rule_graph.evaluate import evaluate_scores
from documents.graphs import bundled
from documents.graphs.parts import Part

F = Fraction


@pytest.mark.parametrize("row", bundled.LIBRARY, ids=lambda row: row["league_kind"])
def test_a_library_graph_loads_and_passes_check_and_dry_run(row):
    graph = model.read(row["definition"])
    assert check.errors(check.check(graph)) == []
    assert dryrun.problems(graph) == []


def form(*questions, maximum=None, factor=1):
    """The run value of an assessed node; ``questions``: ``(ratings, top)``."""
    return {
        "factor": F(factor),
        "questions": [
            {"key": f"q{i}", "ratings": [F(r) for r in ratings], "top": F(top)}
            for i, (ratings, top) in enumerate(questions)
        ],
        "max": F(maximum if maximum is not None else sum(top for _r, top in questions)),
    }


def chain_score(kind, form_value, percent=0):
    """A lone chain's part score (to 0.01) and its normalized value."""
    part = Part(f"{kind}:1", "Item", kind)
    chain = bundled.chain_for(part, prefix="x")
    graph = bundled.new_graph("Item")
    bundled.add_chain(graph, chain)
    graph["nodes"].append(bundled.node_of("result", "result", 9, 0))
    bundled.connect(graph, "x_score.score", "result.score")
    outputs = {}
    run = {"x_item": {**form_value, "factor": F(100 - percent, 100)}}
    total = evaluate_scores(graph, {1: run}, node_outputs=outputs)[1]
    return total, outputs[1]["x_norm"]["normalized"]


def library(kind):
    return next(r["definition"] for r in bundled.LIBRARY if r["league_kind"] == kind)


def judged(role, *ratings, top=10):
    """The run values of one role's assessed node: one reviewer per rating."""
    slug = bundled.slug(role)
    return {
        f"{slug}_item": form((list(ratings), top)),
    }


def rescue_runs(**over):
    runs = {
        "run_1": {"score": F(90), "max": None},
        "challenge_1": {"score": F(40), "max": None},
        # documents 8, 7, 9 of 10; the interview 6 of 10
        **judged("document#1", 8),
        **judged("document#2", 7),
        **judged("document#3", 9),
        **judged("interview#1", 6),
    }
    return {**runs, **over}


def soccer_runs(place, *, interview=4, typed_interview=None):
    return {
        "gameplay": {"score": None if place is None else F(place), "max": None},
        **judged("document#1", 8),
        **judged("document#2", 7),
        **judged("document#3", 9),
        **judged("interview#1", interview, top=5),
        "hand_interview": typed_interview,
        "hand_sportsmanship": F(2),
        "hand_community": F(4),
    }
