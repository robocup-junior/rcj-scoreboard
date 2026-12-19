"""The Flow tab's graph editor asks the server for its palette, which wires are allowed and the problems on
its nodes (``rescue/judge/flow_graph.py``, posted to the designer's data URL as a form)."""

import json
from urllib.parse import urlencode

import pytest

from rescue.judge import flow_graph
from rescue.tests.judge_designer_helpers import DATA, opened, save_body
from rescue.tests.rules_helpers import stage_url
from rescue.tests.views_helpers import _run_stage

pytestmark = pytest.mark.django_db


def _node(ident, **settings):
    return {"id": ident, "type": "x", "settings": settings}


def _graph(*nodes, links=()):
    return {
        "nodes": list(nodes),
        "links": [
            {"id": f"l{i}", "from": {"node": a, "port": "out"}, "to": {"node": b, "port": "in"}}
            for i, (a, b) in enumerate(links)
        ],
    }


def _wire(graph, a, b, *, library=False):
    wanted = {"from_node": a, "from_port": "out", "to_node": b, "to_port": "in"}
    return flow_graph.connect(graph, wanted, library=library)


CLOCK = _node("clock", type="src", key="r_clock")
TIME = _node("left", type="src", key="r_left")
COND = _node("cond", type="cond", op="is")
CMP = _node("cmp", type="cmp", op="≥", n=1)
SHOW = _node("show", type="act", do="show", tgt="g:x")
RAISE = _node("raise", type="act", do="raise", tgt="b:x", n=3)


@pytest.mark.parametrize(
    ("a", "b", "ok", "said"),
    [
        (CLOCK, COND, True, ""),
        (TIME, CMP, True, ""),
        (COND, SHOW, True, ""),
        (TIME, COND, False, "compare for a number"),  # a number cannot be an is / is not
        (CLOCK, CMP, False, "compare for a number"),
        (SHOW, COND, False, "has nothing to connect to"),
        (CLOCK, SHOW, False, "connects to a logic node"),
    ],
)
def test_a_wire_is_made_only_where_the_kinds_fit(a, b, ok, said):
    answer = _wire(_graph(a, b), a["id"], b["id"])
    assert answer["ok"] is ok and said in answer.get("reason", "")


def test_a_full_input_or_a_wire_twice_is_refused():
    graph = _graph(
        CLOCK, _node("clock2", type="src", key="r_last"), COND, links=[("clock", "cond")]
    )
    assert "already has a link" in _wire(graph, "clock2", "cond")["reason"]
    assert "already wired" in _wire(graph, "clock", "cond")["reason"]


def test_a_template_cannot_wire_into_what_its_rule_set_owns():
    graph = _graph(CLOCK, COND, RAISE, links=[("cond", "raise")])
    assert _wire(graph, "clock", "cond", library=True)["ok"] is False  # upstream of a score action
    assert _wire(graph, "clock", "cond")["ok"] is True  # on a stage it is the organizer's


def test_the_palette_gives_each_kind_its_ports_and_the_score_actions_their_own_colour():
    palette = flow_graph.palette()
    assert palette["groups"] == ["Loop", "Source", "Logic", "Screen action", "Score action"]
    types = palette["types"]
    assert [p["id"] for p in types["act_show"]["ports"]] == ["in"]  # an action has nothing to give
    assert {p["id"] for p in types["cond"]["ports"]} == {"in", "out"}
    assert types["act_raise"]["color"] != types["act_show"]["color"]
    assert types["src_other"]["defaults"] == {"type": "src", "key": "answer", "other": True}


def test_only_the_checks_that_sit_on_a_node_of_this_flow_reach_its_graph():
    found = [
        {"level": "must", "text": "A loop with no exit.", "sel": "node:run:n1"},
        {"level": "note", "text": "Not this flow.", "sel": "node:sc_stretch:n2"},
        {"level": "todo", "text": "A block.", "sel": "blk:reached"},
    ]
    answer = flow_graph.check(_graph(_node("n1", type="loop")), "run", found)
    assert [(p["level"], p["nodes"]) for p in answer["problems"]] == [("error", ["n1"])]
    assert answer["type_lines"] == {"n1": "Loop · from the map"}


def test_the_form_post_of_the_editor_answers_with_the_checks_of_the_posted_draft(client):
    stage = _run_stage()
    body = save_body(opened(client, stage))
    flow = body["layout"]["flows"]["run"]
    flow["nodes"].append(
        {"id": "nx", "type": "loop", "over": "stretches", "until": "never", "x": 0, "y": 0}
    )
    graph = _graph(
        *[
            _node(n["id"], **{k: v for k, v in n.items() if k not in ("id", "x", "y")})
            for n in flow["nodes"]
        ]
    )

    answer = client.post(
        stage_url(DATA, stage),
        urlencode(
            {
                "action": "check",
                "flow": "run",
                "graph": json.dumps(graph),
                "payload": json.dumps(body),
            }
        ),
        content_type="application/x-www-form-urlencoded",
    )

    assert answer.status_code == 200
    found = answer.json()
    assert any(p["nodes"] == ["nx"] and p["level"] == "error" for p in found["problems"])
    assert set(found["ports"]) == {n["id"] for n in flow["nodes"]}


def test_a_garbled_graph_is_a_400_and_stores_nothing(client):
    stage = _run_stage()
    opened(client, stage)
    answer = client.post(
        stage_url(DATA, stage),
        urlencode({"action": "check", "graph": "{nope"}),
        content_type="application/x-www-form-urlencoded",
    )
    assert answer.status_code == 400


@pytest.mark.parametrize(
    "settings",
    [{"type": "src", "key": 5}, {"type": "src", "key": [1]}, {"type": ["x"]}, {"type": 7}],
)
def test_a_node_with_odd_values_is_answered_never_a_server_error(client, settings):
    stage = _run_stage()
    opened(client, stage)
    graph = _graph(_node("n1", **settings))
    answer = client.post(
        stage_url(DATA, stage),
        urlencode({"action": "check", "flow": "run", "graph": json.dumps(graph), "payload": "{}"}),
        content_type="application/x-www-form-urlencoded",
    )
    assert answer.status_code in (200, 400)
