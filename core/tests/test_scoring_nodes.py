"""Node kinds of the scoring graphs (documents, interviews, Overall): evaluation, check, fields, summaries.

Pure tests with hand-computed numbers; no database.
"""

from fractions import Fraction as F

import pytest

from core.rule_graph import catalogue, dryrun, fields, summary
from core.rule_graph.check import check, errors
from core.rule_graph.evaluate import evaluate_scores
from core.rule_graph.model import FORMAT, VERSION


def make(scope, nodes, *wires):
    """A graph from ``(id, type, settings)`` nodes and ``"a.port > b.port"`` wires."""
    links = []
    for w in wires:
        a, b = (side.strip().split(".", 1) for side in w.split(">"))
        links.append(
            {
                "id": f"{a[0]}:{a[1]}>{b[0]}:{b[1]}",
                "from": {"node": a[0], "port": a[1]},
                "to": {"node": b[0], "port": b[1]},
            }
        )
    return {
        "format": FORMAT,
        "version": VERSION,
        "name": "t",
        "league": scope,
        "nodes": [{"id": i, "type": t, "settings": s or {}, "label": ""} for i, t, s in nodes],
        "links": links,
    }


def codes(graph, level=None):
    return {p.code for p in check(graph) if level is None or p.level == level}


def form(*rating_lists, top=10, maximum=0):
    return {
        "questions": [
            {"ratings": [F(r) for r in ratings], "top": F(top)} for ratings in rating_lists
        ],
        "max": F(maximum),
    }


def judged(kind, settings=None):
    """form -> <kind> -> sum -> result."""
    return make(
        "document",
        [("f", "form", None), ("c", kind, settings), ("s", "sum", None), ("r", "result", None)],
        "f.scores > c.scores",
        "c.value > s.in",
        "s.out > r.score",
    )


def one(graph, run, node="f"):
    return evaluate_scores(graph, {"t": {node: run}})["t"]


@pytest.mark.parametrize(
    ("kind", "settings", "ratings", "top", "expected"),
    [
        ("trim", {"drop": 1, "from": 5}, [1, 2, 3, 4, 10], 10, 3),  # (2+3+4)/3
        ("trim", {"drop": 1, "from": 5}, [1, 2, 3, 4], 10, F(5, 2)),  # 4 judges: plain 10/4
        ("trim", {"drop": 2, "from": 3}, [1, 2, 3, 4, 10], 10, 3),  # only the middle one stays
        ("trim", {"drop": 2, "from": 3}, [1, 2, 3, 4], 10, F(5, 2)),  # 4 is not more than 2*2
        ("avg", {}, [1, 2, 3, 4, 10], 10, 4),  # 20/5
        ("avg", {}, [4, 5], 3, 3),  # 4.5 is held to the question's top
        ("median", {}, [9, 1, 5], 10, 5),
        ("median", {}, [1, 2, 3, 10], 10, F(5, 2)),  # (2+3)/2
        ("avg", {}, [], 10, 0),  # nobody scored
    ],
)
def test_combine_judges_per_question(kind, settings, ratings, top, expected):
    assert one(judged(kind, settings), form(ratings, top=top)) == expected


def test_questions_add_up_and_missing_form_is_zero():
    two = form([1, 3], [2, 2])  # averages 2 and 2
    assert one(judged("avg"), two) == 4
    assert one(judged("avg"), None) == 0


def test_penalty_takes_percent_off():
    g = make(
        "document",
        [("n", "number", {"value": "80"}), ("p", "penalty_percent", None),
         ("x", "penalty", None), ("r", "result", None)],
        "n.value > x.score", "p.percent > x.percent", "x.result > r.score",
    )  # fmt: skip
    assert one(g, F(25), "p") == 60  # 80 * (100 - 25) / 100


def overall(node_type, settings, extra=()):
    """part a (and b) -> <node> -> result; ``extra`` adds wires."""
    return make(
        "overall",
        [("a", "part", None), ("b", "part", None), ("n", node_type, settings), ("r", "result", None)],
        "a.score > n.value", "n.normalized > r.score", *extra,
    )  # fmt: skip


def parts(**scores):
    return {k: {"a": {"score": F(v), "max": F(100)}} for k, v in scores.items()}


@pytest.mark.parametrize(
    ("settings", "extra", "expected"),
    [
        ({"mode": "none", "to": "100"}, (), {"x": 80, "y": 40}),
        ({"mode": "max", "maximum": "200", "to": "100"}, (), {"x": 40, "y": 20}),  # 80/200*100
        (
            {"mode": "max", "maximum": "200", "to": "100"},
            ("a.max > n.maximum",),
            {"x": 80, "y": 40},
        ),
        ({"mode": "best", "to": "100"}, (), {"x": 100, "y": 50}),  # 80/80, 40/80
        ({"mode": "best", "to": "10"}, (), {"x": 10, "y": 5}),
        ({"mode": "max", "maximum": "0", "to": "100"}, (), {"x": 0, "y": 0}),  # zero divisor
    ],
)
def test_normalize_modes(settings, extra, expected):
    graph = overall("normalize", settings, extra)
    graph["nodes"] = [n for n in graph["nodes"] if n["id"] != "b"]
    assert evaluate_scores(graph, parts(x=80, y=40)) == expected


def test_normalize_best_is_zero_when_nobody_scored():
    graph = overall("normalize", {"mode": "best", "to": "100"})
    graph["nodes"] = [n for n in graph["nodes"] if n["id"] != "b"]
    assert evaluate_scores(graph, parts(x=0, y=0)) == {"x": 0, "y": 0}


@pytest.mark.parametrize(
    ("place", "points"), [(1, 30), (3, 25), (4, 24), (30, 0), (None, 0), (0, 0)]
)  # first three listed, then 28 - place, never below 0
def test_places_points(place, points):
    g = make(
        "overall",
        [("h", "hand", None), ("p", "places", {"top": "30, 27, 25", "base": "28"}), ("r", "result", None)],
        "h.value > p.place", "p.points > r.score",
    )  # fmt: skip
    assert evaluate_scores(g, {"t": {"h": None if place is None else F(place)}}) == {"t": points}


@pytest.mark.parametrize(
    ("mode", "expected"),
    [("percent", 60), ("points", 200)],  # 80/100*50 + 20/100*100 ; 2*50 + 1*100
)
def test_weighted_percent_and_points(mode, expected):
    weights = ("80", "20") if mode == "percent" else ("2", "1")
    entries = [
        {"key": "a", "label": "A", "weight": weights[0]},
        {"key": "b", "label": "B", "weight": weights[1]},
    ]
    g = make(
        "overall",
        [("a", "part", None), ("b", "part", None), ("w", "weighted", {"mode": mode, "entries": entries}),
         ("r", "result", None)],
        "a.score > w.in.a", "b.score > w.in.b", "w.total > r.score",
    )  # fmt: skip
    run = {"a": {"score": F(50)}, "b": {"score": F(100)}}
    assert evaluate_scores(g, {"t": run}) == {"t": expected}


def test_weighted_ports_follow_entries_and_unwired_entry_counts_zero():
    entries = [{"key": "a", "label": "A", "weight": "50"}, {"key": "b", "weight": "50"}]
    node = {"type": "weighted", "settings": {"entries": entries}}
    assert [p.id for p in catalogue.ports_of(node)] == ["in.a", "in.b", "total"]
    g = make(
        "overall",
        [("a", "part", None), ("w", "weighted", {"mode": "percent", "entries": entries}),
         ("r", "result", None)],
        "a.score > w.in.a", "w.total > r.score",
    )  # fmt: skip
    assert evaluate_scores(g, {"t": {"a": {"score": F(80)}}}) == {"t": 40}  # 50/100*80


def test_all_teams_are_scored_and_none_input_is_zero():
    g = judged("avg")
    teams = {"x": {"f": form([2, 4])}, "y": {"f": None}, "z": {}}
    assert evaluate_scores(g, teams) == {"x": 3, "y": 0, "z": 0}


# --- check -------------------------------------------------------------------------------------


def test_wrong_scope_both_ways():
    doc = judged("avg")
    doc["nodes"].append({"id": "p", "type": "places", "settings": {}})
    rescue = make("line", [("f", "final", None), ("x", "form", None)])
    assert "wrong-scope" in codes(doc, "error")
    assert "wrong-scope" in codes(rescue, "error")
    assert [p.message for p in check(rescue) if p.code == "wrong-scope"] == [
        "“Judges' form” cannot be used in this kind of graph; take it out."
    ]


def test_a_valid_scoring_graph_has_no_problems_and_one_result_rule():
    g = judged("trim", {"drop": 1, "from": 5})
    assert check(g) == []
    g["nodes"].append({"id": "r2", "type": "result", "settings": {}})
    assert "final-count" in codes(g, "error")


def test_column_into_result_is_refused():
    g = make(
        "document",
        [("f", "form", None), ("c", "avg", None), ("r", "result", None)],
        "f.scores > c.scores", "c.value > r.score",
    )  # fmt: skip
    assert "column-at-final" in codes(g, "error")


@pytest.mark.parametrize(
    ("node", "port", "out"),
    [
        ("penalty", "score", "result"),
        ("normalize", "value", "normalized"),
        ("places", "place", "points"),
        ("weighted", "in.a", "total"),
    ],
)
def test_per_question_column_into_a_one_number_node_is_refused(node, port, out):
    settings = {"entries": [{"key": "a", "weight": "1"}]} if node == "weighted" else {}
    g = make(
        "document",
        [("f", "form", None), ("c", "avg", None), ("x", node, settings), ("r", "result", None)],
        "f.scores > c.scores", f"c.value > x.{port}", f"x.{out} > r.score",
    )  # fmt: skip
    found = [p for p in check(g) if p.code == "needs-scalar"]
    assert [p.nodes for p in found] == [["x", "c"]]
    assert "add a Sum" in found[0].message


def test_result_graphs_say_score_not_final_score():
    g = make("document", [("f", "form", None)])
    assert [p.message for p in check(g) if p.code == "final-count"] == [
        "There is no Score; add exactly one."
    ]


def test_unused_input_note_does_not_name_the_judge_screen():
    g = judged("avg")
    g["nodes"].append({"id": "p", "type": "penalty_percent", "settings": {}})
    note = next(p for p in check(g) if p.code == "unused-input")
    assert "judge screen" not in note.message
    assert "no-binds" not in codes(g)


def _weighted(weights, mode="percent", wired=("a", "b")):
    entries = [
        {"key": k, "label": k.upper(), "weight": w} for k, w in zip("ab", weights, strict=False)
    ]
    return make(
        "overall",
        [("a", "part", None), ("b", "part", None), ("w", "weighted", {"mode": mode, "entries": entries}),
         ("r", "result", None)],
        *[f"{k}.score > w.in.{k}" for k in wired], "w.total > r.score",
    )  # fmt: skip


@pytest.mark.parametrize(
    ("weights", "mode", "wired", "notes"),
    [
        (("80", "20"), "percent", ("a", "b"), set()),
        (("80", "10"), "percent", ("a", "b"), {"weights-total"}),
        (("80", "20.005"), "percent", ("a", "b"), set()),  # inside the 0.01 tolerance
        (("80", "10"), "points", ("a", "b"), set()),
        (
            ("80", "20"),
            "percent",
            ("a",),
            {"entry-unwired", "weights-total", "unused-input"},
        ),  # part b feeds nothing
    ],
)
def test_weighted_notes(weights, mode, wired, notes):
    graph = _weighted(weights, mode, wired)
    found = {p.code for p in check(graph) if p.level == "note"}
    assert found == notes
    assert not errors(check(graph))


@pytest.mark.parametrize(
    ("node", "settings", "code"),
    [
        ("trim", {"drop": 0, "from": 5}, "setting-type"),
        ("normalize", {"mode": "weird"}, "setting-type"),
        ("normalize", {"mode": "max", "to": "abc"}, "number-value"),
        ("places", {"top": "30, x", "base": "28"}, "number-value"),
        ("weighted", {"mode": "percent", "entries": [{"key": "a", "weight": "1"}, {"key": "a", "weight": "1"}]}, "setting-type"),
        ("weighted", {"mode": "percent", "entries": [{"key": "a", "weight": "many"}]}, "number-value"),
        ("allstages", {"combine": "median"}, "setting-type"),
        ("hand", {"key": "sport", "max": "100000"}, "setting-type"),
        ("hand", {"key": "sport", "max": "0"}, "setting-type"),
    ],
)  # fmt: skip
def test_scoring_settings_are_validated(node, settings, code):
    g = make("overall", [("n", node, settings), ("r", "result", None)])
    assert code in codes(g, "error")


# --- palette, fields, summaries, dry run -----------------------------------------------------------


def test_palette_holds_only_the_scope_of_the_graph():
    doc, line = catalogue.describe("document"), catalogue.describe("line")
    assert {"form", "trim", "penalty", "result", "sum"} <= set(doc["types"])
    assert not {"part", "places", "final"} & set(doc["types"])
    assert "scores" in doc["linkTypes"]
    assert "scores" not in line["linkTypes"] and "form" not in line["types"]
    assert "Overall" not in line["groups"] and "Combine judges" in doc["groups"]


def test_wire_of_judges_scores_only_fits_a_combine_node():
    g = make("document", [("f", "form", None), ("s", "sum", None)])
    assert not catalogue.can_connect(g, "f", "scores", "s", "in")[0]


def _read(node_type, values, settings=None):
    node = {"type": node_type, "settings": settings or {}}
    return fields.read_settings(node, values)


def test_pop_up_fields_read_and_refuse():
    out, errs = _read("trim", {"drop": "2", "from": "7"})
    assert (out["settings"], errs) == ({"drop": 2, "from": 7}, {})
    assert "drop" in _read("trim", {"drop": "0"})[1]
    out, errs = _read("normalize", {"mode": "best", "maximum": "1,5", "to": "100"})
    assert (out["settings"], errs) == ({"mode": "best", "maximum": "1.5", "to": "100"}, {})
    assert "mode" in _read("normalize", {"mode": "x"})[1]
    entries = [
        {"key": "a", "label": "A", "weight": "80"},
        {"key": "b", "label": "B", "weight": "20"},
    ]
    out, errs = _read("weighted", {"mode": "points", "entries": entries})
    assert (out["settings"], errs) == ({"mode": "points", "entries": entries}, {})
    dup = _read("weighted", {"entries": [entries[0], entries[0]]})[1]
    assert "entries" in dup


def test_pop_up_shows_stored_weights_as_text():
    node = {"type": "weighted", "settings": {"entries": [{"key": "a", "label": "A", "weight": 50}]}}
    assert fields.current_values(node)["entries"] == [{"key": "a", "label": "A", "weight": "50"}]


@pytest.mark.parametrize(
    ("node_type", "settings", "line"),
    [
        ("trim", {"drop": 1, "from": 5}, "trimmed, drop 1 from 5 judges"),
        ("normalize", {"mode": "best", "to": "100"}, "to the best team, scale 100"),
        ("normalize", {"mode": "none"}, "no scaling"),
        ("places", {"top": "30, 27", "base": "28"}, "30, 27, then 28 \u2212 place"),
        (
            "weighted",
            {"mode": "percent", "entries": [{"weight": "80"}, {"weight": "20"}]},
            "80 / 20 %",
        ),
        ("allstages", {"combine": "sum"}, "sum of stages"),
        ("normalize", {"mode": ["x"]}, ""),
    ],
)
def test_summary_lines(node_type, settings, line):
    assert summary.summary_of({"type": node_type, "settings": settings}) == line


def test_dry_run_names_the_node_that_cannot_score():
    ok = judged("avg")
    assert dryrun.problems(ok) == []
    bad = make(
        "document",
        [("n", "number", {"value": "1"}), ("p", "penalty_percent", None),
         ("d", "divide", None), ("r", "result", None)],
        "n.value > d.a", "p.percent > d.b", "d.out > r.score",
    )  # fmt: skip
    found = dryrun.problems(bad)  # the first synthetic team has penalty percent 0
    assert [(p.code, p.nodes) for p in found] == [("dry-run", ["d"])]
