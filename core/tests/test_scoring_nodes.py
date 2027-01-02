"""Node kinds of the scoring graphs (scope `ranking`): evaluation, check, fields, summaries.

Pure tests with hand-computed numbers; no database.
"""

from fractions import Fraction as F

import pytest

from core.rule_graph import catalogue, dryrun, fields, summary, upgrade
from core.rule_graph.check import analyse, check, port_kinds
from core.rule_graph.evaluate import NodeError, evaluate_scores
from core.rule_graph.model import FORMAT, VERSION
from core.web.widgets import PickGroup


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
            {"key": f"q{i}", "ratings": [F(r) for r in ratings], "top": F(top)}
            for i, ratings in enumerate(rating_lists, 1)
        ],
        "max": F(maximum),
    }


def judged(kind, settings=None):
    """form -> <kind> -> sum -> result."""
    return make(
        "ranking",
        [("f", "assessed", None), ("c", kind, settings), ("s", "sum", None), ("r", "result", None)],
        "f.scores > c.scores",
        "c.value > s.in",
        "s.out > r.score",
    )


def one(graph, run, node="f"):
    return evaluate_scores(graph, {"t": {node: run}})["t"]


def questions_item(*keys):
    return (
        "f",
        "assessed",
        {"part": "document:1", "questions": [{"key": k, "top": "10"} for k in keys]},
    )


@pytest.mark.parametrize("order", [("a", "b"), ("b", "a")])
def test_per_question_columns_of_different_length_are_refused_in_either_order(order):
    g = make(
        "ranking",
        [("a", "assessed", None), ("b", "assessed", None), ("ca", "avg", None),
         ("cb", "avg", None), ("best", "max", None), ("s", "sum", None), ("r", "result", None)],
        "a.scores > ca.scores",
        "b.scores > cb.scores",
        *(f"c{side}.value > best.values" for side in order),
        "best.out > s.in",
        "s.out > r.score",
    )  # fmt: skip
    rows = {"a": 3, "b": 0}
    run = {"a": form([6], [7], [5]), "b": form()}
    first, second = (rows[side] for side in order)
    with pytest.raises(NodeError) as refused:
        evaluate_scores(g, {"t": run})
    assert (refused.value.node_id, str(refused.value)) == (
        "best",
        f"“Highest” combines columns with {first} and {second} questions; "
        "they must have the same questions.",
    )


@pytest.mark.parametrize("second", ["b.scores > cb.scores", "b.q.1 > cb.scores"])
def test_the_trial_scoring_leaves_the_number_of_questions_to_the_real_scoring(second):
    """A node keeps the questions its rubric dropped, so the stored number can differ from it."""

    def item(node_id, *keys):
        return (node_id, *questions_item(*keys)[1:])

    g = make(
        "ranking",
        [item("a", "1"), item("b", "1", "2", "3"), ("ca", "avg", None),
         ("cb", "avg", None), ("best", "max", None), ("s", "sum", None), ("r", "result", None)],
        "a.scores > ca.scores",
        second,
        "ca.value > best.values",
        "cb.value > best.values",
        "best.out > s.in",
        "s.out > r.score",
    )  # fmt: skip
    assert dryrun.problems(g) == []


def test_nothing_can_be_wired_into_a_typed_in_score():
    assert [p.dir for p in catalogue.ports_of({"type": "hand", "settings": {}})] == ["out", "out"]
    g = make(
        "ranking",
        [("n", "number", {"value": "7"}), ("h", "hand", {"key": "k", "max": "10"}),
         ("r", "result", None)],
        "n.value > h.else", "h.value > r.score",
    )  # fmt: skip
    refused = [p for p in check(g) if p.code == "typed-in-input"]
    assert [p.level for p in refused] == ["error"] and refused[0].nodes == ["n", "h"]
    assert catalogue.can_connect(g, "n", "value", "h", "else") == (
        False,
        "That port does not exist.",
    )


def test_an_older_graph_with_a_link_into_a_typed_in_score_gets_an_if_and_scores_the_same():
    old = make(
        "ranking",
        [("n", "number", {"value": "7"}), ("h", "hand", {"key": "k", "max": "10"}),
         ("r", "result", None)],
        "n.value > h.else", "h.value > r.score",
    )  # fmt: skip
    new, notes = upgrade.typed_in_links(old)

    assert len(notes) == 1 and "typed-in score" in notes[0]
    assert check(new) == []
    assert [n["type"] for n in new["nodes"]] == ["number", "hand", "result", "if"]
    for typed, expected in ((F(4), 4), (None, 7)):  # what the old input did
        assert evaluate_scores(new, {"t": {"h": typed}}) == {"t": expected}
    assert upgrade.typed_in_links(new) == (new, [])


def overall(node_type, settings, extra=()):
    """part a (and b) -> <node> -> result; ``extra`` adds wires."""
    return make(
        "ranking",
        [("a", "competition", None), ("b", "competition", None), ("n", node_type, settings), ("r", "result", None)],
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


# --- check -------------------------------------------------------------------------------------


def test_questions_of_a_form_must_have_clean_keys_and_numbers():
    questions = [{"key": "a", "top": "x"}, {"key": "a", "top": "1"}]
    g = make("ranking", [("n", "assessed", {"questions": questions}), ("r", "result", None)])
    found = [p for p in check(g) if p.level == "error" and p.field == "questions"]
    assert sorted(p.code for p in found) == [
        "number-value",
        "setting-type",
    ]  # top "x"; key "a" twice


def test_a_port_shows_only_kinds_the_scoring_legend_has():
    g = make(
        "ranking",
        [("h", "hand", None), ("i", "if", None), ("a", "number", None), ("b", "number", None)],
    )
    allowed = catalogue.link_kinds("ranking")
    kinds = port_kinds(g, analyse(g)[1], allowed)
    assert kinds["i"]["condition"] == ["yesno"]  # without the filter it also says yesno_rows
    assert "yesno_rows" in port_kinds(g, analyse(g)[1])["i"]["condition"]
    assert kinds["i"]["out"] == [
        "number",
        "number_rows",
    ]  # nothing wired yet: it may follow a column
    g = make(
        "ranking",
        [("i", "if", None), ("a", "number", None), ("b", "number", None)],
        "a.value > i.then", "b.value > i.else",
    )  # fmt: skip
    # The condition is left unwired: that it takes no column comes from the legend, not from a link.
    assert port_kinds(g, analyse(g)[1], allowed)["i"]["out"] == ["number"]
    assert port_kinds(g, analyse(g)[1])["i"]["out"] == ["number", "number_rows"]


@pytest.mark.parametrize(
    ("node", "port", "out"),
    [
        ("normalize", "value", "normalized"),
        ("places", "place", "points"),
        ("weighted", "in.a", "total"),
        ("mean", "terms", "out"),
        ("part_score", "value", "score"),
    ],
)
def test_per_question_column_into_a_one_number_node_is_refused(node, port, out):
    settings = {"entries": [{"key": "a", "weight": "1"}]} if node == "weighted" else {}
    g = make(
        "ranking",
        [("f", "assessed", None), ("c", "avg", None), ("x", node, settings), ("r", "result", None)],
        "f.scores > c.scores", f"c.value > x.{port}", f"x.{out} > r.score",
    )  # fmt: skip
    found = [p for p in check(g) if p.code == "needs-scalar"]
    assert [p.nodes for p in found] == [["x", "c"]]
    assert "add a Sum" in found[0].message


@pytest.mark.parametrize(
    ("node", "settings", "code"),
    [
        ("trim", {"drop": 0, "from": 5}, "setting-type"),
        ("normalize", {"mode": "weird"}, "setting-type"),
        ("round", {"decimals": 7}, "setting-type"),
        ("round", {"mode": "down"}, "setting-type"),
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
    g = make("ranking", [("n", node, settings), ("r", "result", None)])
    assert code in codes(g, "error")


# --- palette, fields, summaries, dry run -----------------------------------------------------------


def _read(node_type, values, settings=None, choices=None):
    node = {"type": node_type, "settings": settings or {}}
    return fields.read_settings(node, values, choices)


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


PICKS = [
    ("", "Nothing"),
    (PickGroup("Documents"), [("document:1", "Safety"), ("document:2", "Poster")]),
    (PickGroup("Interviews"), [("interview:4", "Panel")]),
]


def test_the_part_pick_only_takes_a_listed_item_and_questions_are_not_a_field():
    choices = {"part": PICKS}
    node = {"type": "assessed", "settings": {"part": "document:1", "questions": [{"key": "q1"}]}}
    assert [f.key for f in fields.fields_for(node, choices)] == ["label", "part"]
    out, errs = _read(
        "assessed", {"part": "interview:4"}, settings=node["settings"], choices=choices
    )
    assert (out["settings"]["part"], errs) == ("interview:4", {})
    assert out["settings"]["questions"] == [{"key": "q1"}]  # kept as stored; the server rewrites it
    assert "part" in _read("assessed", {"part": "document:9"}, choices=choices)[1]  # a removed pick
    assert _read("assessed", {"part": ""}, choices=choices)[1] == {}
    assert fields.fields_for({"type": "assessed"})[1].kind == "text"  # no choices: plain text
    assert fields.fields_for({"type": "number"}, choices)[1].key == "value"  # never elsewhere


def test_round_pop_up():
    out, errs = _read("round", {"decimals": "2", "mode": "even"})
    assert (out["settings"], errs) == ({"decimals": 2, "mode": "even"}, {})
    assert "decimals" in _read("round", {"decimals": "7"})[1]
    assert fields.current_values({"type": "round"})["decimals"] == 0  # stored without settings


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
            "= 100 %",
        ),
        (
            "weighted",
            {"mode": "percent", "entries": [{"weight": "80"}, {"weight": "10"}]},
            "= 90 %",
        ),
        (
            "weighted",
            {"mode": "points", "entries": [{"weight": "2"}, {"weight": "1"}]},
            "\u00d7 2 / 1",
        ),
        (
            "assessed",
            {"questions": [{"top": "10"}] * 6 + [{"top": "2.5"}]},
            "7 questions \u00b7 max 62.5",
        ),
        ("assessed", {"part": "document:1", "questions": []}, ""),
        ("competition", {"part": "gameplay"}, "place"),
        ("competition", {"part": "stage:3"}, "score"),
        ("allstages", {"combine": "sum"}, "sum of stages"),
        ("round", {}, "half up"),
        ("round", {"decimals": 2, "mode": "even"}, "2 decimals, half to even"),
        ("round", {"decimals": 0, "mode": "even"}, "whole number, half to even"),
        ("part_score", {}, ""),
        ("normalize", {"mode": ["x"]}, ""),
    ],
)
def test_summary_lines(node_type, settings, line):
    assert summary.summary_of({"type": node_type, "settings": settings}) == line


def test_dry_run_names_the_node_that_cannot_score():
    ok = judged("avg")
    assert dryrun.problems(ok) == []
    bad = make(
        "ranking",
        [("n", "number", {"value": "1"}), ("c", "competition", None),
         ("d", "divide", None), ("r", "result", None)],
        "n.value > d.a", "c.score > d.b", "d.out > r.score",
    )  # fmt: skip
    found = dryrun.problems(bad)  # the first synthetic team's competition score is 0
    assert [(p.code, p.nodes) for p in found] == [("dry-run", ["d"])]


def _chain(items):
    """assessed nodes feeding a trim -> sum -> part_score -> result chain."""
    nodes = [(i, "assessed", None) for i in items]
    nodes += [
        ("t", "trim", None),
        ("s", "sum", None),
        ("p", "part_score", None),
        ("r", "result", None),
    ]
    wires = [f"{i}.scores > t.scores" for i in items] + [
        "t.value > s.in",
        "s.out > p.value",
        "p.score > r.score",
    ]
    return make("ranking", nodes, *wires)


@pytest.mark.parametrize(("items", "bad"), [(["a"], False), ([], True), (["a", "b"], True)])
def test_part_score_follows_exactly_one_assessed_node(items, bad):
    found = [p for p in check(_chain(items)) if p.code == "part-score-item"]
    assert bool(found) is bad
    if found:
        assert found[0].nodes == ["p", *items]
        assert "exactly one document or interview" in found[0].message


def test_vanished_ports_drop_their_links_and_count_them():
    g = _chain(["a"])
    g["nodes"][0]["settings"] = {"questions": [{"key": "q1"}]}
    g["links"].append(
        {"id": "x", "from": {"node": "a", "port": "q.q1"}, "to": {"node": "t", "port": "scores"}}
    )
    assert catalogue.drop_vanished_links(g, "a") == 0
    g["nodes"][0]["settings"] = {"questions": [{"key": "q2"}]}
    assert catalogue.drop_vanished_links(g, "a") == 1
    assert "x" not in {link["id"] for link in g["links"]}


@pytest.mark.parametrize(
    ("part", "line"),
    [
        ("document:3", "Document"),
        ("interview#1", "Interview"),  # a library graph keeps role keys
        ("document#2", "Document"),
        ("", "Pick a document or interview"),
    ],
)
def test_assessed_type_line_follows_the_kind_of_the_pick(part, line):
    assert summary.type_line_of({"type": "assessed", "settings": {"part": part}}) == line
