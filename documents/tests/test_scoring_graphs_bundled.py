"""The bundled scoring graphs: each library row loads and passes the check and the dry run, and the
chains and totals give hand-computed scores. The numbers are by hand, not from the old formulas."""

from fractions import Fraction

import pytest

from core.rule_graph import check, dryrun, model
from core.rule_graph.evaluate import evaluate_scores
from documents.graphs import bundled
from documents.graphs.parts import DOCUMENT, INTERVIEW, Part

F = Fraction


@pytest.mark.parametrize("row", bundled.LIBRARY, ids=lambda row: row["league_kind"])
def test_a_library_graph_loads_and_passes_check_and_dry_run(row):
    graph = model.read(row["definition"])
    assert check.errors(check.check(graph)) == []
    assert dryrun.problems(graph) == []


@pytest.mark.sweep
def test_the_library_has_a_row_per_selectable_catalog_league_with_its_sports_graph():
    kinds = {row["league_kind"]: row for row in bundled.LIBRARY}
    assert len(kinds) == 10  # 5 soccer + 5 rescue
    assert "gameplay" in {
        n["settings"].get("part") for n in kinds["soccer_vision"]["definition"]["nodes"]
    }
    assert "run#1" in {
        n["settings"].get("part") for n in kinds["rescue_maze"]["definition"]["nodes"]
    }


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


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("kind", "form_value", "percent", "score", "share"),
    [
        # 5 reviewers trim the 1 and the 10: (2 + 3 + 4) / 3 = 3; 3 of 10 is 30%.
        (DOCUMENT, form(([1, 2, 3, 4, 10], 10)), 0, F(3), F(30)),
        # 4 reviewers are not trimmed: (1 + 2 + 3 + 10) / 4 = 4.
        (DOCUMENT, form(([1, 2, 3, 10], 10)), 0, F(4), F(40)),
        # 6 + 6 = 12, less 25%: 12 * 75 / 100 = 9 of 20.
        (DOCUMENT, form(([6, 6], 10), ([6, 6], 10)), 25, F(9), F(45)),
        # 10 + 10 = 20 but the rubric maximum is 15.
        (DOCUMENT, form(([10], 10), ([10], 10), maximum=15), 0, F(15), F(100)),
        # nobody scored: 0.
        (DOCUMENT, form(([], 10)), 0, F(0), F(0)),
        # (1 + 1 + 1 + 2) / 4 = 1.25; * 98 / 100 = 1.225, a tie: rounds half to even, 1.22.
        (DOCUMENT, form(([1, 1, 1, 2], 10)), 2, F(122, 100), F(122, 10)),
        # An interview has no penalty: (3 + 4 + 5) / 3 = 4, plus 5 from one interviewer = 9 of 10.
        (INTERVIEW, form(([3, 4, 5], 5), ([5], 5)), 0, F(9), F(90)),
        # No rubric at all: the share of a maximum of 0 is 0.
        (INTERVIEW, form(maximum=0), 0, F(0), F(0)),
    ],
)
def test_a_judged_chain(kind, form_value, percent, score, share):
    assert chain_score(kind, form_value, percent) == (score, share)


@pytest.mark.sweep
def test_an_assessed_node_has_a_port_per_rubric_question_for_a_rule_about_one_question():
    graph = bundled.new_graph("One question")
    questions = [{"key": "a", "label": "A", "top": "10"}, {"key": "b", "label": "B", "top": "10"}]
    graph["nodes"] = [
        bundled.node_of("item", "assessed", 0, 0, part="document:1", questions=questions),
        bundled.node_of("avg", "avg", 1, 0),
        bundled.node_of("sum", "sum", 2, 0),
        bundled.node_of("result", "result", 3, 0),
    ]
    bundled.connect(graph, "item.q.a", "avg.scores")
    bundled.connect(graph, "avg.value", "sum.in")
    bundled.connect(graph, "sum.out", "result.score")
    assert check.errors(check.check(model.read(graph))) == []
    value = {
        "questions": [
            {"key": "a", "ratings": [F(4), F(6)], "top": F(10)},
            {"key": "b", "ratings": [F(10)], "top": F(10)},
        ],
        "max": F(20),
    }
    # Only question a counts: (4 + 6) / 2 = 5; the 10 of question b is not wired.
    assert evaluate_scores(graph, {1: {"item": value}})[1] == 5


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


@pytest.mark.sweep
def test_rescue_total_is_80_percent_run_and_20_percent_documents():
    total = evaluate_scores(library("rescue_line"), {1: rescue_runs()})[1]
    # documents 80%, 70%, 90% -> mean 80; 0.8 * 90 + 0.2 * 80 = 72 + 16. The challenge and the
    # interview weigh 0.
    assert total == 88


@pytest.mark.sweep
def test_rescue_total_with_other_weights():
    graph = bundled.default_definition("rescue_line")
    weights = next(n for n in graph["nodes"] if n["type"] == "weighted")
    for entry, weight in zip(weights["settings"]["entries"], ("50", "30", "10", "10"), strict=True):
        entry["weight"] = weight
    total = evaluate_scores(graph, {1: rescue_runs()})[1]
    # 0.5 * 90 + 0.3 * 40 + 0.1 * 80 + 0.1 * 60 (the interview 6 of 10) = 45 + 12 + 8 + 6.
    assert total == 71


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


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("place", "gameplay"),
    [(1, 30), (2, 27), (3, 25), (4, 24), (27, 1), (28, 0), (40, 0), (None, 0)],
)
def test_soccer_gameplay_points(place, gameplay):
    total = evaluate_scores(library("soccer_vision"), {1: soccer_runs(place)})[1]
    # Besides the gameplay: documents mean 80% of 13 = 10.4; the interview 4 of 5 = 80% of 5 = 4;
    # sportsmanship 2; community 4.
    assert total == F(gameplay) + F(104, 10) + 4 + 2 + 4


@pytest.mark.sweep
def test_soccer_typed_interview_score_replaces_the_computed_one():
    graph = library("soccer_vision")
    computed = evaluate_scores(graph, {1: soccer_runs(2)})[1]
    typed = evaluate_scores(graph, {1: soccer_runs(2, typed_interview=F(3))})[1]
    # 27 + 10.4 + (4 computed | 3 typed) + 2 + 4
    assert (computed, typed) == (F(4740, 100), F(4640, 100))


@pytest.mark.sweep
def test_a_league_without_documents_or_interviews_is_just_its_parts():
    parts = [Part("gameplay", "Gameplay", "gameplay")]
    graph = bundled.soccer_graph(parts)
    assert check.errors(check.check(model.read(graph))) == []
    run = {"gameplay": {"score": F(1), "max": None}, "hand_sportsmanship": F(3)}
    assert evaluate_scores(graph, {1: run})[1] == 33  # 30 + 3
