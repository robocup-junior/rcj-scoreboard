"""Node kinds of the scoring graphs (scope `ranking`): evaluation, check, fields, summaries.

Pure tests with hand-computed numbers; no database.
"""

from fractions import Fraction as F

import pytest

from core.rule_graph import catalogue, changes, dryrun, fields, model, summary, upgrade
from core.rule_graph.check import analyse, check, errors
from core.rule_graph.evaluate import NodeError, evaluate_scores
from core.rule_graph.model import FORMAT, VERSION
from core.rule_graph.port_kinds import port_kinds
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


@pytest.mark.sweep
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


@pytest.mark.sweep
def test_questions_add_up_and_missing_form_is_zero():
    two = form([1, 3], [2, 2])  # averages 2 and 2
    assert one(judged("avg"), two) == 4
    assert one(judged("avg"), None) == 0


def questions_item(*keys):
    return (
        "f",
        "assessed",
        {"part": "document:1", "questions": [{"key": k, "top": "10"} for k in keys]},
    )


@pytest.mark.sweep
def test_per_question_port_gives_one_question_and_a_removed_question_counts_zero():
    g = make(
        "ranking",
        [questions_item("q1", "gone"), ("t", "trim", {"drop": 1, "from": 5}), ("s", "sum", None),
         ("r", "result", None)],
        "f.q.q1 > t.scores", "t.value > s.in", "s.out > r.score",
    )  # fmt: skip
    ratings = form([1, 2, 3, 4, 10], [9, 9, 9, 9, 9])
    assert one(g, ratings) == 3  # q1: (2+3+4)/3; the second question is not read
    g["nodes"][0]["settings"]["questions"] = [{"key": "gone", "top": "10"}]
    g["links"][0]["from"]["port"] = "q.gone"
    assert one(g, ratings) == 0  # the rubric has no such question: no ratings


@pytest.mark.sweep
def test_form_ports_follow_the_questions_and_skip_unusable_keys():
    questions = [
        {"key": "a", "label": "Aim"}, {"key": "a"}, {"key": ""}, {"key": "x.y"}, {"key": "b/c"}, {"key": "b"},
    ]  # fmt: skip
    node = {"type": "assessed", "settings": {"questions": questions}}
    ports = {p.id: p.label for p in catalogue.ports_of(node)}
    assert ports == {
        "scores": "all questions", "max": "maximum", "factor": "on-time factor", "q.a": "Aim", "q.b": "b",
    }  # fmt: skip


@pytest.mark.sweep
def test_mean_averages_the_wired_numbers():
    g = make(
        "ranking",
        [("a", "number", {"value": "1"}), ("b", "number", {"value": "2"}),
         ("c", "number", {"value": "6"}), ("m", "mean", None), ("r", "result", None)],
        "a.value > m.terms", "b.value > m.terms", "c.value > m.terms", "m.out > r.score",
    )  # fmt: skip
    assert evaluate_scores(g, {"t": {}}) == {"t": 3}  # (1+2+6)/3
    g["links"] = g["links"][3:]
    assert evaluate_scores(g, {"t": {}}) == {"t": 0}  # nothing wired: 0


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ({}, 9),  # 9.025 with no settings: whole number, half up (as before)
        ({"decimals": 2, "mode": "up"}, F("9.03")),  # 902.5 goes up to 903
        ({"decimals": 2, "mode": "even"}, F("9.02")),  # 902.5 goes to the even 902
        ({"decimals": 0, "mode": "even"}, 9),
    ],
)
def test_round_decimals_and_mode(settings, expected):
    g = make(
        "ranking",
        [("n", "number", {"value": "9.025"}), ("o", "round", settings), ("r", "result", None)],
        "n.value > o.in", "o.out > r.score",
    )  # fmt: skip
    assert evaluate_scores(g, {"t": {}}) == {"t": expected}


@pytest.mark.sweep
@pytest.mark.parametrize(("typed", "expected"), [(F(4), 4), (None, 7), (F(0), 0)])
def test_a_typed_in_score_says_whether_it_was_typed_and_an_if_picks_the_computed_number_otherwise(
    typed, expected
):
    g = make(
        "ranking",
        [("n", "number", {"value": "7"}), ("h", "hand", {"key": "k", "max": "10"}),
         ("i", "if", None), ("r", "result", None)],
        "h.typed > i.condition", "h.value > i.then", "n.value > i.else", "i.out > r.score",
    )  # fmt: skip
    assert check(g) == []
    assert evaluate_scores(g, {"t": {"h": typed}}) == {"t": expected}  # a typed 0 counts as typed
    g["links"] = [g["links"][1], g["links"][3]]
    g["links"][0]["to"] = {"node": "r", "port": "score"}
    assert evaluate_scores(g, {"t": {"h": None}}) == {"t": 0}  # nothing typed: 0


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


@pytest.mark.sweep
def test_part_score_passes_the_value_on_and_can_be_read_back():
    g = make(
        "ranking",
        [("n", "number", {"value": "7"}), ("p", "part_score", None),
         ("r", "result", None)],
        "n.value > p.value", "p.score > r.score",
    )  # fmt: skip
    outputs = {}
    assert evaluate_scores(g, {"t": {}}, node_outputs=outputs) == {"t": 7}
    assert outputs["t"]["p"] == {"score": 7}


@pytest.mark.sweep
def test_on_time_factor_scales_the_score_and_defaults_to_one():
    g = make(
        "ranking",
        [("a", "assessed", None), ("m", "multiply", None), ("n", "number", {"value": "80"}),
         ("r", "result", None)],
        "n.value > m.factors", "a.factor > m.factors", "m.out > r.score",
    )  # fmt: skip
    assert one(g, {"factor": F(3, 4)}, "a") == 60  # 80 * (100 - 25) / 100
    assert one(g, {}, "a") == 80  # no factor in the run value: handed in on time
    assert one(g, None, "a") == 80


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


@pytest.mark.sweep
def test_normalize_best_is_zero_when_nobody_scored():
    graph = overall("normalize", {"mode": "best", "to": "100"})
    graph["nodes"] = [n for n in graph["nodes"] if n["id"] != "b"]
    assert evaluate_scores(graph, parts(x=0, y=0)) == {"x": 0, "y": 0}


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("place", "points"), [(1, 30), (3, 25), (4, 24), (30, 0), (None, 0), (0, 0)]
)  # first three listed, then 28 - place, never below 0
def test_places_points(place, points):
    g = make(
        "ranking",
        [("h", "hand", None), ("p", "places", {"top": "30, 27, 25", "base": "28"}), ("r", "result", None)],
        "h.value > p.place", "p.points > r.score",
    )  # fmt: skip
    assert evaluate_scores(g, {"t": {"h": None if place is None else F(place)}}) == {"t": points}


@pytest.mark.sweep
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
        "ranking",
        [("a", "competition", None), ("b", "competition", None), ("w", "weighted", {"mode": mode, "entries": entries}),
         ("r", "result", None)],
        "a.score > w.in.a", "b.score > w.in.b", "w.total > r.score",
    )  # fmt: skip
    run = {"a": {"score": F(50)}, "b": {"score": F(100)}}
    assert evaluate_scores(g, {"t": run}) == {"t": expected}


@pytest.mark.sweep
def test_weighted_ports_follow_entries_and_unwired_entry_counts_zero():
    entries = [{"key": "a", "label": "A", "weight": "50"}, {"key": "b", "weight": "50"}]
    node = {"type": "weighted", "settings": {"entries": entries}}
    labels = {p.id: p.label for p in catalogue.ports_of(node)}
    assert labels == {"in.a": "A \u00b7 50 %", "in.b": "b \u00b7 50 %", "total": "total"}
    node["settings"]["mode"] = "points"
    assert catalogue.ports_of(node)[0].label == "A \u00b7 x 50"
    g = make(
        "ranking",
        [("a", "competition", None), ("w", "weighted", {"mode": "percent", "entries": entries}),
         ("r", "result", None)],
        "a.score > w.in.a", "w.total > r.score",
    )  # fmt: skip
    assert evaluate_scores(g, {"t": {"a": {"score": F(80)}}}) == {"t": 40}  # 50/100*80


@pytest.mark.sweep
def test_all_teams_are_scored_and_none_input_is_zero():
    g = judged("avg")
    teams = {"x": {"f": form([2, 4])}, "y": {"f": None}, "z": {}}
    assert evaluate_scores(g, teams) == {"x": 3, "y": 0, "z": 0}


# --- check -------------------------------------------------------------------------------------


@pytest.mark.sweep
def test_wrong_scope_both_ways():
    ranking = judged("avg")
    ranking["nodes"].append({"id": "p", "type": "final", "settings": {}})
    rescue = make("line", [("f", "final", None), ("x", "assessed", None)])
    assert "wrong-scope" in codes(ranking, "error")
    assert "wrong-scope" in codes(rescue, "error")
    assert [p.message for p in check(rescue) if p.code == "wrong-scope"] == [
        "“Document or interview” cannot be used in this kind of graph; take it out."
    ]


@pytest.mark.sweep
def test_a_valid_scoring_graph_has_no_problems_and_one_result_rule():
    g = judged("trim", {"drop": 1, "from": 5})
    assert check(g) == []
    g["nodes"].append({"id": "r2", "type": "result", "settings": {}})
    assert "final-count" in codes(g, "error")


def test_questions_of_a_form_must_have_clean_keys_and_numbers():
    questions = [{"key": "a", "top": "x"}, {"key": "a", "top": "1"}]
    g = make("ranking", [("n", "assessed", {"questions": questions}), ("r", "result", None)])
    found = [p for p in check(g) if p.level == "error" and p.field == "questions"]
    assert ["Row 1" in p.message for p in found] == [True]  # top "x"
    questions[0]["top"] = "1"
    assert any("“a” appears twice" in p.message for p in check(g))


@pytest.mark.sweep
def test_link_to_a_question_port_that_is_gone_is_port_missing():
    g = make(
        "ranking",
        [questions_item("q1"), ("a", "avg", None), ("s", "sum", None), ("r", "result", None)],
        "f.q.q1 > a.scores", "a.value > s.in", "s.out > r.score",
    )  # fmt: skip
    assert check(g) == []
    g["nodes"][0]["settings"]["questions"] = []
    assert "port-missing" in codes(g, "error")


@pytest.mark.sweep
def test_judges_scores_keep_one_kind_and_combine_gives_numbers_per_row():
    g = judged("avg")
    kinds = port_kinds(g, analyse(g).rows, catalogue.link_kinds("ranking"))
    assert kinds["f"]["scores"] == ["scores"]
    assert kinds["c"] == {"scores": ["scores"], "value": ["number_rows"]}
    assert kinds["s"]["in"] == ["number_rows"] and kinds["r"]["score"] == ["number"]


def test_a_port_shows_only_kinds_the_scoring_legend_has():
    g = make(
        "ranking",
        [("h", "hand", None), ("i", "if", None), ("a", "number", None), ("b", "number", None)],
    )
    allowed, every_kind = catalogue.link_kinds("ranking"), tuple(catalogue.LINK_TYPES)
    kinds = port_kinds(g, analyse(g).rows, allowed)
    assert kinds["i"]["condition"] == ["yesno"]  # without the filter it also says yesno_rows
    assert "yesno_rows" in port_kinds(g, analyse(g).rows, every_kind)["i"]["condition"]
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
    assert port_kinds(g, analyse(g).rows, allowed)["i"]["out"] == ["number"]
    assert port_kinds(g, analyse(g).rows, every_kind)["i"]["out"] == ["number", "number_rows"]


@pytest.mark.sweep
def test_column_into_result_is_refused():
    g = make(
        "ranking",
        [("f", "assessed", None), ("c", "avg", None), ("r", "result", None)],
        "f.scores > c.scores", "c.value > r.score",
    )  # fmt: skip
    assert "column-at-final" in codes(g, "error")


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


def _two_columns(first, second):
    """Two per-question columns added row by row, then summed; ``a`` and ``b`` are two documents."""
    keys = {"questions": [{"key": k, "top": "10"} for k in ("q1", "q2")]}
    return make(
        "ranking",
        [("a", "assessed", keys), ("b", "assessed", keys), ("x", "avg", None),
         ("y", "median", None), ("add", "add", None), ("s", "sum", None), ("r", "result", None)],
        f"{first} > x.scores", f"{second} > y.scores", "x.value > add.terms",
        "y.value > add.terms", "add.out > s.in", "s.out > r.score",
    )  # fmt: skip


@pytest.mark.parametrize(
    ("first", "second", "total"),
    [
        ("a.scores", "b.scores", None),  # 1 question and 3: was 6 one way, an IndexError the other
        ("b.scores", "b.q.q1", None),  # all questions and one of them: was 2 or an IndexError
        ("b.scores", "b.scores", 12),  # the same questions twice: (1+2+3) * 2
        ("a.q.q1", "b.q.q2", 7),  # one question each: 5 + 2
    ],
)
def test_a_graph_the_check_accepts_scores_the_same_in_any_link_order(first, second, total):
    g = _two_columns(first, second)
    run = {"t": {"a": form([5]), "b": form([1], [2], [3])}}
    for graph in (g, {**g, "links": g["links"][::-1]}):
        if total is None:
            assert codes(graph, "error") == {"column-mismatch"}
            with pytest.raises(NodeError, match="different lists"):
                evaluate_scores(graph, run)
        else:
            assert codes(graph, "error") == set()
            assert evaluate_scores(graph, run) == {"t": total}


def test_an_average_without_scores_yet_is_per_question_but_no_other_list():
    g = _two_columns("a.scores", "b.scores")
    g["links"] = g["links"][1:]
    assert codes(g, "error") == {"needs-input"}
    assert set(analyse(g)[1]) == {"x", "y", "add"}


@pytest.mark.sweep
def test_result_graphs_say_score_not_final_score():
    g = make("ranking", [("f", "assessed", None)])
    assert [p.message for p in check(g) if p.code == "final-count"] == [
        "There is no Score; add exactly one."
    ]


@pytest.mark.sweep
def test_unused_input_note_does_not_name_the_judge_screen():
    g = judged("avg")
    g["nodes"].append({"id": "p", "type": "competition", "settings": {}})
    note = next(p for p in check(g) if p.code == "unused-input")
    assert "judge screen" not in note.message
    assert "no-binds" not in codes(g)


def _weighted(weights, mode="percent", wired=("a", "b")):
    entries = [
        {"key": k, "label": k.upper(), "weight": w} for k, w in zip("ab", weights, strict=False)
    ]
    return make(
        "ranking",
        [("a", "competition", None), ("b", "competition", None), ("w", "weighted", {"mode": mode, "entries": entries}),
         ("r", "result", None)],
        *[f"{k}.score > w.in.{k}" for k in wired], "w.total > r.score",
    )  # fmt: skip


@pytest.mark.sweep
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
    ("node", "settings"),
    [
        ("trim", {"drop": 0, "from": 5}),
        ("normalize", {"mode": "weird"}),
        ("round", {"decimals": 7}),
        ("round", {"mode": "down"}),
        ("normalize", {"mode": "max", "to": "abc"}),
        ("places", {"top": "30, x", "base": "28"}),
        ("weighted", {"mode": "percent", "entries": [{"key": "a", "weight": "1"}, {"key": "a", "weight": "1"}]}),
        ("weighted", {"mode": "percent", "entries": [{"key": "a", "weight": "many"}]}),
        ("allstages", {"combine": "median"}),
        ("hand", {"key": "sport", "max": "100000"}),
        ("hand", {"key": "sport", "max": "0"}),
    ],
)  # fmt: skip
def test_scoring_settings_are_validated(node, settings):
    g = make("ranking", [("n", node, settings), ("r", "result", None)])
    assert "setting" in codes(g, "error")
    assert _read(node, settings)[1], "the pop-up refuses what Save refuses"


# --- palette, fields, summaries, dry run -----------------------------------------------------------


@pytest.mark.sweep
def test_palette_holds_only_the_scope_of_the_graph():
    doc, line = catalogue.describe("ranking"), catalogue.describe("line")
    assert {"assessed", "competition", "trim", "mean", "part_score", "result", "sum"} <= set(
        doc["types"]
    )
    assert "final" not in doc["types"] and "result" not in line["types"]
    assert "scores" in doc["linkTypes"]
    assert list(line["linkTypes"]) == ["number", "yesno", "number_rows", "yesno_rows"]
    assert list(doc["linkTypes"])[-1] == "scores"  # the legend ends with the judges' scores
    assert (
        "number_rows" in doc["linkTypes"] and "yesno_rows" not in doc["linkTypes"]
    )  # nothing there gives it
    assert "scores" not in line["linkTypes"] and "assessed" not in line["types"]
    assert "Overall" not in line["groups"] and "Combine judges" in doc["groups"]


@pytest.mark.sweep
def test_wire_of_judges_scores_only_fits_a_combine_node():
    g = make("ranking", [("f", "assessed", None), ("s", "sum", None)])
    assert not catalogue.can_connect(g, "f", "scores", "s", "in")[0]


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
    assert (
        fields.current_values({"type": "round", "settings": {}})["decimals"] == 0
    )  # stored without settings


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


@pytest.mark.sweep
def test_dry_run_fills_the_forms_own_questions_and_leaves_one_team_without_a_typed_score():
    g = make(
        "ranking",
        [questions_item("q1", "q2"), ("t", "trim", {"drop": 1, "from": 5}), ("s", "sum", None),
         ("h", "hand", {"key": "k", "max": "5"}), ("d", "divide", None), ("r", "result", None)],
        "f.q.q2 > t.scores", "t.value > s.in", "s.out > d.a", "h.value > d.b", "d.out > r.score",
    )  # fmt: skip
    found = dryrun.problems(g)  # team 2 has no typed score and no `else`: the divisor is 0
    assert [(p.code, p.nodes) for p in found] == [("dry-run", ["d"])]


@pytest.mark.sweep
@pytest.mark.parametrize(("scope", "level"), [("ranking", "note"), ("line", "error")])
def test_a_node_that_leads_nowhere_is_a_note_only_in_scoring_graphs(scope, level):
    final = "result" if scope == "ranking" else "final"
    g = make(scope, [("n", "number", {"value": "1"}), ("a", "add", None), (final, final, None)])
    found = {p.code: p.level for p in check(g) if p.code == "dangling"}
    assert found == {"dangling": level}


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


@pytest.mark.sweep
def test_folding_a_node_is_not_a_change():
    a, b = _chain(["a"]), _chain(["a"])
    b["nodes"][0]["open"] = True
    assert model.content_hash(a) == model.content_hash(b)
    assert changes.sentences(a, b) == []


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
