"""The score actions of the judge screen's flows as the rule set's score rules (rescue/judge/flow_rules.py)."""

import copy
import json

import pytest

from rescue.judge import controls, flow_rules, screen
from rescue.judge.flow_rules import FlowError
from rescue.rules import library
from rescue.rules.layout.check import MUST, check
from rescue.rules.layout.model import scoring_part
from rescue.rules.layout.starter import starter
from rescue.rules.models import version_hash

ENTRIES = {
    e["name"]: e["definition"]
    for e in json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
}
LINE, MAZE = ENTRIES["Rescue Line 2027"], ENTRIES["Rescue Maze 2027"]

BLOCKS = [
    {
        "id": "reached",
        "kind": "yesno",
        "label": "Checkpoint reached",
        "link": {"control": "reached"},
    },
    {
        "id": "lop",
        "kind": "counter",
        "label": "Lack of progress",
        "link": {"input": "in_stretches", "field": "lop"},
    },
    {"id": "check", "kind": "checkbox", "label": "Tidy", "link": {"input": "in_exit"}},
]


def node(id_, type_, **rest):
    return {"id": id_, "type": type_, "x": 0, "y": 0, **rest}


def doc(nodes, links, blocks=BLOCKS, key="stretch"):
    return {
        "blocks": copy.deepcopy(blocks),
        "groups": [{"id": "stretch", "label": "Stretch", "members": ["reached", "lop"]}],
        "flows": {key: {"nodes": nodes, "links": [{"from": a, "to": b} for a, b in links]}},
    }


def targets(graph=LINE):
    return screen.Targets.of(graph, starter(graph), {})


def reached_no(do="raise", **act):
    return doc(
        [
            node("s", "src", key="answer", block="reached"),
            node("c", "cond", val="no"),
            node("a", "act", do=do, tgt="b:lop", scope="stretch", n=3, **act),
        ],
        [("s", "c"), ("c", "a")],
    )


def _the_line_flow_of_the_template_compiles_to_the_starters_rules_and_its_version():
    rules = flow_rules.compile(reached_no(), targets())
    assert [{k: v for k, v in r.items() if k != "id"} for r in rules] == [
        {k: v for k, v in r.items() if k != "id"} for r in starter(LINE)["score_rules"]
    ]
    assert rules[0]["id"] == "stretch.a"  # the lists of the other stretch rows come after it
    layout = {**starter(LINE), "score_rules": rules}
    assert scoring_part(layout) == scoring_part(starter(LINE))
    assert version_hash(LINE, layout) == version_hash(LINE, {})


def _a_maze_flow_with_screen_actions_only_has_no_score_rules():
    flow = doc(
        [
            node("l", "loop", over="once", until="sign"),
            node("a", "act", do="show", tgt="g:stretch"),
        ],
        [("l", "a")],
    )
    assert flow_rules.compile(flow, targets(MAZE)) == []


def _rules_come_in_flow_order_whatever_order_the_document_lists_the_flows():
    flow = reached_no()
    other = copy.deepcopy(flow["flows"]["stretch"])
    flow["groups"].append({"id": "zz", "label": "Zone", "members": []})
    flow["groups"].insert(0, {"id": "aa", "label": "Aa", "members": []})
    flow["flows"] = {"zz": other, "stretch": other, "aa": other}
    ids = [r["id"] for r in flow_rules.compile(flow, targets())]
    assert ids == ["aa.a", "aa.a.list1", "stretch.a", "stretch.a.list1", "zz.a", "zz.a.list1"]
    flow["flows"] = dict(reversed(flow["flows"].items()))
    assert [r["id"] for r in flow_rules.compile(flow, targets())] == ids


def _conditions_comparisons_and_or_not_and_the_run_flow_map_and_run_facts_compile_to_an_expression():
    nodes = [
        node("zone", "src", key="m_zone"),
        node("victims", "src", key="m_victims"),
        node("left", "src", key="r_left"),
        node("kind", "src", key="m_kind"),
        node("is_zone", "cond", val="yes"),
        node("many", "cmp", op="≥", n=3),
        node("short", "cmp", op="<", n=60),
        node("is_black", "cond", val="black"),
        node("not_black", "not"),
        node("both", "and"),
        node("either", "or"),
        node("no_time", "not"),
        node("act", "act", do="add", tgt="i:in_stretches.lop", scope="stretch", n=2),
    ]
    links = [
        ("zone", "is_zone"),
        ("victims", "many"),
        ("left", "short"),
        ("kind", "is_black"),
        ("is_black", "not_black"),
        ("is_zone", "both"),
        ("many", "both"),
        ("short", "no_time"),
        ("both", "either"),
        ("no_time", "either"),
        ("either", "act"),
        ("not_black", "act"),
    ]
    (rule, *_) = flow_rules.compile(doc(nodes, links), targets())
    assert rule["if"] == {
        "any": [
            {
                "any": [
                    {
                        "all": [
                            {"is": {"map": "zone"}, "value": "yes"},
                            {"cmp": {"map": "victims"}, "op": "≥", "n": 3},
                        ]
                    },
                    {"not": {"cmp": {"run": "left"}, "op": "<", "n": 60}},
                ]
            },
            {"not": {"is": {"map": "kind"}, "value": "black"}},
        ]
    }
    assert (rule["op"], rule["input"], rule["field"], rule["n"], rule["scope"]) == (
        "add",
        "in_stretches",
        "lop",
        2,
        "stretch",
    )


def _a_loop_starts_an_action_always_and_an_unconnected_condition_never():
    nodes = [
        node("l", "loop", over="stretches", until="end"),
        node("c", "cond", val="yes"),
        node("a", "act", do="set", tgt="i:in_stretches.lop", n=0),
        node("b", "act", do="add", tgt="i:in_stretches.lop", n=1),
    ]
    rules = flow_rules.compile(doc(nodes, [("l", "a"), ("c", "b")]), targets())
    always, never = (next(r for r in rules if r["id"] == f"stretch.{n}") for n in "ab")
    assert always["if"] == {"all": []} and always["op"] == "set" and always["value"] == 0
    assert always["scope"] == "stretch"  # a stretch list's field belongs to the stretch
    assert never["if"] == {"any": []}


def _the_target_of_a_score_action_is_the_input_a_block_links_to_or_one_named_directly():
    flow = reached_no()
    flow["flows"]["stretch"]["nodes"][2]["tgt"] = "b:check"
    (rule,) = flow_rules.compile(flow, targets())
    assert (rule["input"], "field" in rule) == ("in_exit", False)
    flow["flows"]["stretch"]["nodes"][2]["tgt"] = "i:in_exit"
    assert flow_rules.compile(flow, targets())[0]["input"] == "in_exit"


A_FLOW_THAT_CANNOT_BE_A_RULE_SAYS_WHY_AND_WHERE_CASES = [
    (
        lambda f: f["blocks"][0].update(kind="checkbox"),
        "Checkpoint reached is not a Yes/No question with rules",
    ),
    (
        lambda f: f["blocks"][0].update(link={"input": "in_exit"}),
        "Checkpoint reached is not a Yes/No question with rules",
    ),
    (
        lambda f: f["blocks"][0].update(link={"control": "gone"}),
        "Checkpoint reached is not a Yes/No question with rules",
    ),
    (lambda f: f["flows"]["stretch"]["nodes"][2].update(n="x"), "needs a whole number"),
    (lambda f: f["flows"]["stretch"]["nodes"][2].update(n=True), "needs a whole number"),
    (lambda f: f["flows"]["stretch"]["nodes"][2].update(tgt=None), "needs a number to change"),
    (lambda f: f["blocks"][1].update(link=None), "is not linked to a number"),
    (
        lambda f: f["flows"]["stretch"]["nodes"][2].update(scope="always"),
        "a stretch, a tile or the run",
    ),
    (
        lambda f: f["flows"]["stretch"]["links"].__setitem__(1, {"from": "s", "to": "a"}),
        "needs a condition",
    ),
]


def _a_flow_that_cannot_be_a_rule_says_why_and_where(change, says):
    flow = reached_no()
    change(flow)
    with pytest.raises(FlowError, match=says) as raised:
        flow_rules.compile(flow, targets())
    assert str(raised.value).startswith("In the flow of group “Stretch”: ")
    assert (raised.value.flow, raised.value.node) == ("stretch", "a")


def _connections_that_come_round_are_refused_but_a_node_two_paths_share_is_not():
    nodes = [
        node("a", "act", do="add", tgt="i:in_stretches.lop", n=1),
        node("x", "and"),
        node("y", "not"),
        node("s", "src", key="m_zone"),
        node("c", "cond", val="yes"),
    ]
    loop = doc(nodes, [("x", "y"), ("y", "x"), ("y", "a"), ("c", "x")])
    with pytest.raises(FlowError, match="come round"):
        flow_rules.compile(loop, targets())

    shared = doc(nodes, [("s", "c"), ("c", "x"), ("c", "y"), ("x", "a"), ("y", "a")])
    (rule, *_) = flow_rules.compile(shared, targets())
    assert rule["if"] == {
        "any": [
            {"all": [{"is": {"map": "zone"}, "value": "yes"}]},
            {"not": {"is": {"map": "zone"}, "value": "yes"}},
        ]
    }


def _a_score_action_is_refused_when_its_conditions_are_too_many_or_too_deep():
    nodes = [node("s", "src", key="m_zone"), node("c0", "cond", val="yes")]
    links = [("s", "c0")]
    for i in range(1, 10):  # a chain of nots, nine deep
        nodes.append(node(f"c{i}", "not"))
        links.append((f"c{i - 1}", f"c{i}"))
    nodes.append(node("a", "act", do="add", tgt="i:in_stretches.lop", n=1))
    links.append(("c9", "a"))
    with pytest.raises(FlowError, match="nested more than 8"):
        flow_rules.compile(doc(nodes, links), targets())

    # two rungs of six ands each: 85 conditions as a tree, 17 nodes as a graph, 6 deep
    nodes = [node("s", "src", key="m_zone"), node("c", "cond", val="yes")]
    links, last = [("s", "c")], "c"
    for rung in range(2):
        nodes.append(node(f"j{rung}", "or"))
        for i in range(6):
            nodes.append(node(f"p{rung}{i}", "and"))
            links += [(last, f"p{rung}{i}"), (f"p{rung}{i}", f"j{rung}")]
        last = f"j{rung}"
    nodes.append(node("a", "act", do="add", tgt="i:in_stretches.lop", n=1))
    links.append((last, "a"))
    with pytest.raises(FlowError, match="more than 40"):
        flow_rules.compile(doc(nodes, links), targets())


# --- the legacy ``when`` kept for the code before score rules ---------------------------------------


def _rule(**change):
    base = {
        "id": "r",
        "if": {"is": {"answer": "reached"}, "value": "no"},
        "op": "add",
        "input": "in_stretches",
        "field": "lop",
        "n": 2,
        "scope": "stretch",
    }
    return {**base, **change}


def _controls():
    return {
        "reached": {"label": "Reached", "kind": "yesno", "per": "round"},
        "ok": {"label": "Ok", "kind": "yesno", "per": "run"},
    }


def _an_add_or_set_on_the_questions_own_row_leaves_one_mirror_rule_and_at_least_none():
    rules = [
        _rule(),
        _rule(id="s", op="set", value=4, **{"if": {"is": {"answer": "reached"}, "value": "yes"}}),
        _rule(id="l", op="at_least", value=3),
    ]
    del rules[1]["n"]
    out = flow_rules.mirror_when(_controls(), rules)
    assert out["reached"]["when"] == [
        {
            "is": False,
            "do": [{"op": "add", "input": "in_stretches", "field": "lop", "n": 2}],
            "mirror": True,
        },
        {
            "is": True,
            "do": [{"op": "set", "input": "in_stretches", "field": "lop", "value": 4}],
            "mirror": True,
        },
    ]
    assert "when" not in out["ok"]
    run = _rule(
        id="c", **{"if": {"is": {"answer": "ok"}, "value": "yes"}}, input="in_count", scope="run"
    )
    del run["field"]
    assert flow_rules.mirror_when(_controls(), [run])["ok"]["when"] == [
        {"is": True, "do": [{"op": "add", "input": "in_count", "n": 2}], "mirror": True}
    ]


A_RULE_THE_OLD_CODE_WOULD_APPLY_DIFFERENTLY_HAS_NO_MIRROR_CASES = [
    {"if": {"is": {"answer": "ok"}, "value": "no"}},  # a per-run question on a stretch field
    {"if": {"all": [{"is": {"answer": "reached"}, "value": "no"}]}},
    {"if": {"not": {"is": {"answer": "reached"}, "value": "yes"}}},
    {"if": {"is": {"map": "zone"}, "value": "yes"}},
    {"if": {"is": {"answer": "gone"}, "value": "no"}},
    {"scope": "tile"},
    {"scope": "run"},
]


def _a_rule_the_old_code_would_apply_differently_has_no_mirror(change):
    assert "when" not in flow_rules.mirror_when(_controls(), [_rule(**change)])["reached"]


def _mirror_when_keeps_other_rules_replaces_old_mirrors_and_is_idempotent():
    controls_in = _controls()
    kept = {"is": True, "do": [{"op": "advance"}]}
    stale = {"is": False, "do": [{"op": "add", "input": "x", "n": 9}], "mirror": True}
    controls_in["reached"]["when"] = [kept, stale]
    once = flow_rules.mirror_when(controls_in, [_rule()])
    assert once["reached"]["when"][0] == kept and len(once["reached"]["when"]) == 2
    assert once["reached"]["when"][1]["do"][0]["n"] == 2
    assert flow_rules.mirror_when(once, [_rule()]) == once
    assert controls_in["reached"]["when"] == [kept, stale]  # the argument is not changed
    assert flow_rules.mirror_when(once, [])["reached"]["when"] == [kept]  # a removed rule goes


def _a_layout_with_a_rule_and_its_mirror_counts_once_hashes_alike_and_passes_the_check():
    layout = starter(LINE)
    layout["controls"] = flow_rules.mirror_when(_controls() | layout["controls"], [_rule()])
    layout["score_rules"] = [_rule()]
    assert layout["controls"]["reached"]["when"][0]["mirror"] is True
    context = controls.FlowContext(rounds=(controls.Round("cp:1"),))
    effects = controls.derive(layout, {"reached": {"cp:1": False}}, context)
    assert effects[("in_stretches", "cp:1", "lop")]["add"] == 2  # not 4

    plain = {
        **layout,
        "controls": {
            k: {x: y for x, y in v.items() if x != "when"} for k, v in layout["controls"].items()
        },
    }
    assert scoring_part(layout) == scoring_part(plain)
    assert version_hash(LINE, layout) == version_hash(LINE, plain)
    assert [p.code for p in check(layout, LINE) if p.level == MUST] == []
    layout["controls"]["reached"]["when"][0]["do"][0]["input"] = "gone"
    assert [p.code for p in check(layout, LINE) if p.level == MUST] == ["control-target"]


def test_the_flows_compile_to_score_rules():
    _the_line_flow_of_the_template_compiles_to_the_starters_rules_and_its_version()
    _a_maze_flow_with_screen_actions_only_has_no_score_rules()
    _rules_come_in_flow_order_whatever_order_the_document_lists_the_flows()
    _conditions_comparisons_and_or_not_and_the_run_flow_map_and_run_facts_compile_to_an_expression()
    _a_loop_starts_an_action_always_and_an_unconnected_condition_never()
    _the_target_of_a_score_action_is_the_input_a_block_links_to_or_one_named_directly()


def test_a_flow_that_cannot_be_a_rule_says_why_and_where():
    for change, says in A_FLOW_THAT_CANNOT_BE_A_RULE_SAYS_WHY_AND_WHERE_CASES:
        _a_flow_that_cannot_be_a_rule_says_why_and_where(change, says)
    _connections_that_come_round_are_refused_but_a_node_two_paths_share_is_not()
    _a_score_action_is_refused_when_its_conditions_are_too_many_or_too_deep()


def test_the_legacy_when_mirrors_only_what_the_old_code_applies_alike():
    _an_add_or_set_on_the_questions_own_row_leaves_one_mirror_rule_and_at_least_none()
    for change in A_RULE_THE_OLD_CODE_WOULD_APPLY_DIFFERENTLY_HAS_NO_MIRROR_CASES:
        _a_rule_the_old_code_would_apply_differently_has_no_mirror(change)
    _mirror_when_keeps_other_rules_replaces_old_mirrors_and_is_idempotent()
    _a_layout_with_a_rule_and_its_mirror_counts_once_hashes_alike_and_passes_the_check()
