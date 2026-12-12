"""The bundled scoring graphs: each loads, passes the check and the dry run, and gives a few
hand-computed scores. The numbers are by hand, not from the old formulas."""

from fractions import Fraction
from types import SimpleNamespace

import pytest

from core.rule_graph import check, dryrun, model
from core.rule_graph.evaluate import evaluate_scores
from documents.graphs import bundled
from documents.graphs.rubric import read_breakdown

F = Fraction


def part(key, kind="run", label=None):
    return SimpleNamespace(key=key, kind=kind, label=label or key)


RESCUE_PARTS = [
    part("stage:1", "run", "Main"),
    part("stage:2", "challenge", "Challenge"),
    part("document:1", "document", "Poster"),
    part("document:2", "document", "Paper"),
    part("interviews", "interviews", "Interviews"),
]
SOCCER_PARTS = [
    part("gameplay", "gameplay"),
    part("document:1", "document", "Poster"),
    part("document:2", "document", "Paper"),
    part("interviews", "interviews", "Interviews"),
]
GRAPHS = {entry["name"]: entry["definition"] for entry in bundled.LIBRARY} | {
    "rescue": bundled.overall_graph("rescue", RESCUE_PARTS),
    "soccer": bundled.overall_graph("soccer", SOCCER_PARTS),
    "soccer without interviews": bundled.overall_graph("soccer", SOCCER_PARTS[:3]),
    "rescue one document": bundled.overall_graph("rescue", RESCUE_PARTS[:3] + RESCUE_PARTS[4:]),
}


@pytest.mark.parametrize("name", GRAPHS)
def test_a_bundled_graph_loads_and_passes_check_and_dry_run(name):
    graph = model.read(GRAPHS[name])
    assert check.errors(check.check(graph)) == []
    assert dryrun.problems(graph) == []


def form(*questions, maximum=None):
    """``questions``: ``(ratings, top)``."""
    return {
        "questions": [
            {"ratings": [F(r) for r in ratings], "top": F(top)} for ratings, top in questions
        ],
        "max": F(maximum if maximum is not None else sum(top for _r, top in questions)),
    }


def rubric_score(kind_name, form_value, percent=0):
    run = {"form": form_value}
    if "percent" in {n["id"] for n in GRAPHS[kind_name]["nodes"]}:
        run["percent"] = F(percent)
    return evaluate_scores(GRAPHS[kind_name], {1: run})[1]


TRIMMED = "Document · trimmed average per question, late penalty"
PLAIN = "Document · plain average, late penalty"
ALWAYS = "Document · drop highest and lowest, always"
INTERVIEW = "Interview · trimmed average per question"


@pytest.mark.parametrize(
    ("name", "form_value", "percent", "expected"),
    [
        # 5 reviewers trim the 1 and the 10: (2 + 3 + 4) / 3.
        (TRIMMED, form(([1, 2, 3, 4, 10], 10)), 0, F(3)),
        # 4 reviewers are not trimmed: (1 + 2 + 3 + 10) / 4.
        (TRIMMED, form(([1, 2, 3, 10], 10)), 0, F(4)),
        # 6 + 6 = 12, less 25%: 12 * 75 / 100.
        (TRIMMED, form(([6, 6], 10), ([6, 6], 10)), 25, F(9)),
        # 10 + 10 = 20, but the rubric maximum is 15.
        (TRIMMED, form(([10], 10), ([10], 10), maximum=15), 0, F(15)),
        # nobody scored: 0.
        (TRIMMED, form(([], 10)), 0, F(0)),
        # the plain average keeps the 1 and the 10: 20 / 5.
        (PLAIN, form(([1, 2, 3, 4, 10], 10)), 0, F(4)),
        # always drops the lowest and the highest, even with 3 reviewers: the 5.
        (ALWAYS, form(([1, 5, 9], 10)), 0, F(5)),
        # 3 interviewers do not trim: (3 + 4 + 5) / 3 = 4, plus 5 from one: 9, no penalty.
        (INTERVIEW, form(([3, 4, 5], 5), ([5], 5)), 0, F(9)),
    ],
)
def test_rubric_graph_scores(name, form_value, percent, expected):
    assert rubric_score(name, form_value, percent) == expected


def test_the_breakdown_reads_each_questions_combined_score_and_the_score_before_the_penalty():
    run = {
        # Five reviewers trim the 1 and the 10: (2 + 3 + 4) / 3; two reviewers: (6 + 6) / 2.
        "form": form(([1, 2, 3, 4, 10], 10), ([6, 6], 10)),
        "percent": F(50),
    }
    outputs = {}
    score = evaluate_scores(GRAPHS[TRIMMED], {1: run}, node_outputs=outputs)[1]
    assert score == F(9, 2)  # (3 + 6) less 50%
    assert read_breakdown(GRAPHS[TRIMMED], outputs[1]) == {
        "averages": [3, 6],
        "before_penalty": 9,
    }
    # The interview graph has no penalty.
    outputs = {}
    evaluate_scores(GRAPHS[INTERVIEW], {1: {"form": run["form"]}}, node_outputs=outputs)
    assert read_breakdown(GRAPHS[INTERVIEW], outputs[1])["before_penalty"] is None


def overall(graph, **parts):
    """The total of one team; ``parts``: ``{node id: {"score", "max"} or a hand value}``."""
    return evaluate_scores(graph, {1: parts, 2: {k: v for k, v in parts.items()}})[1]


DOCS = {
    "part_document_1": {"score": F(8), "max": F(10)},
    "part_document_2": {"score": F(10), "max": F(20)},
}


def test_rescue_overall_defaults_to_80_20():
    total = overall(
        GRAPHS["rescue"],
        part_stage_1={"score": F(70), "max": F(0)},
        part_stage_2={"score": F(40), "max": F(0)},
        part_interviews={"score": F(90), "max": F(0)},
        **DOCS,
    )
    # documents: (8/10 = 80% + 10/20 = 50%) / 2 = 65; 0.8 * 70 + 0.2 * 65 = 56 + 13.
    assert total == 69


def test_rescue_overall_with_weights():
    graph = bundled.overall_graph(
        "rescue",
        RESCUE_PARTS,
        {"stage:1": 50, "stage:2": 30, "documents": 10, "interviews": 10},
    )
    total = overall(
        graph,
        part_stage_1={"score": F(70), "max": F(0)},
        part_stage_2={"score": F(40), "max": F(0)},
        part_interviews={"score": F(90), "max": F(0)},
        **DOCS,
    )
    # 0.5 * 70 + 0.3 * 40 + 0.1 * 65 + 0.1 * 90 = 35 + 12 + 6.5 + 9.
    assert total == F(125, 2)


@pytest.mark.parametrize(
    ("place", "points"),
    [(1, 30), (2, 27), (3, 25), (4, 24), (27, 1), (28, 0), (40, 0), (None, 0)],
)
def test_soccer_overall_gameplay_points(place, points):
    total = overall(
        GRAPHS["soccer without interviews"],
        part_gameplay={"score": None if place is None else F(place), "max": None},
        part_document_1={"score": F(0), "max": F(10)},
        part_document_2={"score": F(0), "max": F(20)},
        hand_interview=F(0),
        hand_sportsmanship=F(0),
        hand_community=F(0),
    )
    assert total == points


def test_soccer_overall_adds_documents_interview_and_hand_scores():
    total = overall(
        GRAPHS["soccer"],
        part_gameplay={"score": F(2), "max": None},
        part_interviews={"score": F(80), "max": F(0)},
        hand_sportsmanship=F(2),
        hand_community=F(4),
        **DOCS,
    )
    # 27 (second place) + 65% of 13 = 8.45 + 80% of 5 = 4 + 2 + 4.
    assert total == F(4545, 100)


def test_a_score_beyond_26_digits_is_kept_exactly():
    from decimal import Decimal

    from documents.graphs.rubric import points

    assert points(F(10**30)) == Decimal(10**30)
    assert points(F(2675, 1000)) == Decimal("2.68")  # half to even: 2.675 -> 2.68 (7 is odd)
