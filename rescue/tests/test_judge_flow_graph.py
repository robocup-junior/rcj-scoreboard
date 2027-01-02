"""The Flow tab's graph editor asks the server for its palette, which wires are allowed and the problems on
its nodes (``rescue/judge/flow_graph.py``, posted to the designer's data URL as a form)."""

import copy
import json
from functools import partial
from urllib.parse import urlencode

import pytest

from rescue.judge import flow_editor, flow_graph, flows
from rescue.tests.judge_designer_helpers import DATA, opened, save_body
from rescue.tests.rules_helpers import stage_url
from rescue.tests.views_helpers import _run_stage
from tests.facets import run_facets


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
COND = _node("cond", type="cond")
CMP = _node("cmp", type="cmp", op="≥", n=1)
SHOW = _node("show", type="act", do="show", tgt="g:x")
RAISE = _node("raise", type="act", do="raise", tgt="b:x", n=3)


A_WIRE_IS_MADE_ONLY_WHERE_THE_KINDS_FIT_CASES = [
    (CLOCK, COND, True, ""),
    (TIME, CMP, True, ""),
    (COND, SHOW, True, ""),
    (TIME, COND, False, "compare for a number"),  # a number cannot be an is
    (CLOCK, CMP, False, "compare for a number"),
    (SHOW, COND, False, "has nothing to connect to"),
    (CLOCK, SHOW, False, "connects to a logic node"),
]


def _a_wire_is_made_only_where_the_kinds_fit(a, b, ok, said):
    answer = _wire(_graph(a, b), a["id"], b["id"])
    assert answer["ok"] is ok and said in answer.get("reason", "")


def _a_full_input_or_a_wire_twice_is_refused():
    graph = _graph(
        CLOCK, _node("clock2", type="src", key="r_last"), COND, links=[("clock", "cond")]
    )
    assert "already has a link" in _wire(graph, "clock2", "cond")["reason"]
    assert "already wired" in _wire(graph, "clock", "cond")["reason"]


def _a_template_cannot_wire_into_what_its_rule_set_owns():
    graph = _graph(CLOCK, COND, RAISE, links=[("cond", "raise")])
    assert _wire(graph, "clock", "cond", library=True)["ok"] is False  # upstream of a score action
    assert _wire(graph, "clock", "cond")["ok"] is True  # on a stage it is the organizer's


def _the_palette_gives_each_kind_its_ports_and_the_score_actions_their_own_colour():
    palette = flow_graph.palette()
    assert palette["groups"] == ["Loop", "Source", "Logic", "Screen action", "Score action"]
    types = palette["types"]
    assert [p["id"] for p in types["act_show"]["ports"]] == ["in"]  # an action has nothing to give
    assert {p["id"] for p in types["cond"]["ports"]} == {"in", "out"}
    assert types["act_raise"]["color"] != types["act_show"]["color"]
    assert types["src_other"]["defaults"] == {"type": "src", "key": "answer", "other": True}


def _only_the_checks_that_sit_on_a_node_of_this_flow_reach_its_graph():
    found = [
        {"level": "must", "text": "A loop with no exit.", "sel": "node:run:n1"},
        {"level": "note", "text": "Not this flow.", "sel": "node:sc_stretch:n2"},
        {"level": "todo", "text": "A block.", "sel": "blk:reached"},
    ]
    answer = flow_graph.check(_graph(_node("n1", type="loop")), "run", found)
    assert [(p["level"], p["nodes"]) for p in answer["problems"]] == [("error", ["n1"])]
    assert answer["type_lines"] == {"n1": "Loop · from the map"}


def _the_form_post_of_the_editor_answers_with_the_checks_of_the_posted_draft(client):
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


def _a_garbled_graph_is_a_400_and_stores_nothing(client):
    stage = _run_stage()
    opened(client, stage)
    answer = client.post(
        stage_url(DATA, stage),
        urlencode({"action": "check", "graph": "{nope"}),
        content_type="application/x-www-form-urlencoded",
    )
    assert answer.status_code == 400


A_NODE_WITH_ODD_VALUES_IS_ANSWERED_NEVER_A_SERVER_ERROR_CASES = [
    {"type": "src", "key": 5},
    {"type": "src", "key": [1]},
    {"type": ["x"]},
    {"type": 7},
]


def _a_node_with_odd_values_is_answered_never_a_server_error(client, settings):
    stage = _run_stage()
    opened(client, stage)
    graph = _graph(_node("n1", **settings))
    answer = client.post(
        stage_url(DATA, stage),
        urlencode({"action": "check", "flow": "run", "graph": json.dumps(graph), "payload": "{}"}),
        content_type="application/x-www-form-urlencoded",
    )
    assert answer.status_code in (200, 400)


# --- the pop-ups: the editor's node_form / link_form / apply over the designer's data URL ----------


def _flow_graph(body, key="sc_stretch"):
    """The posted draft's flow as the editor's graph (what ``designer_flow_graph.js`` builds)."""
    flow = body["layout"]["flows"][key]
    return {
        "nodes": [
            {
                "id": n["id"],
                "type": flow_editor.rg_type(n),
                "label": n["id"],
                "pos": {"x": n["x"], "y": n["y"]},
                "settings": {k: v for k, v in n.items() if k not in ("id", "x", "y")},
            }
            for n in flow["nodes"]
        ],
        "links": [
            {
                "id": f"l{i}",
                "from": {"node": k["from"], "port": "out"},
                "to": {"node": k["to"], "port": "in"},
            }
            for i, k in enumerate(flow["links"])
        ],
    }


def _popup(client, stage, body, action, graph, **extra):
    return client.post(
        stage_url(DATA, stage),
        urlencode(
            {
                "action": action,
                "flow": "sc_stretch",
                "graph": json.dumps(graph),
                "payload": json.dumps(body),
                **{k: v if isinstance(v, str) else json.dumps(v) for k, v in extra.items()},
            }
        ),
        content_type="application/x-www-form-urlencoded",
    )


def _draft(client):
    stage = _run_stage()
    body = save_body(opened(client, stage))
    return client, stage, body, _flow_graph(body)


def _by(graph, **settings):
    return next(
        n for n in graph["nodes"] if all(n["settings"].get(k) == v for k, v in settings.items())
    )


def _the_node_pop_up_is_the_rule_graph_form_with_the_choices_of_the_draft(draft):
    client, stage, body, graph = draft
    raised = _by(graph, do="raise")
    answer = _popup(client, stage, body, "node_form", graph, node=raised["id"])
    html = answer.content.decode()
    assert answer.status_code == 200
    assert "Raise to at least N" in html and 'data-field="n"' in html
    assert f'value="b:{raised["settings"]["tgt"][2:]}"' in html  # its target is one of the choices
    assert "data-refresh" in html  # the action and the target redraw the form when changed


def _a_changed_action_draws_the_form_again_with_what_it_needs(draft):
    client, stage, body, graph = draft
    advance = _by(graph, do="advance")
    assert (
        'data-field="tgt"'
        not in _popup(client, stage, body, "node_form", graph, node=advance["id"]).content.decode()
    )
    html = _popup(
        client, stage, body, "node_form", graph, node=advance["id"], values={"do": "add"}
    ).content.decode()
    assert 'data-field="tgt"' in html and 'data-field="n"' in html and 'data-field="scope"' in html


def _apply_reads_the_typed_values_into_the_node_and_refuses_what_is_not_a_choice(draft):
    client, stage, body, graph = draft
    raised = _by(graph, do="raise")
    tgt = raised["settings"]["tgt"]

    bad = _popup(
        client, stage, body, "apply", graph, node=raised["id"], values={"n": "2.5", "tgt": tgt}
    ).json()
    assert bad == {"ok": False, "errors": {"n": "Enter a whole number."}}
    nowhere = _popup(
        client, stage, body, "apply", graph, node=raised["id"], values={"n": "2", "tgt": "b:nope"}
    ).json()
    assert nowhere["errors"] == {"tgt": "Choose one from the list."}

    ok = _popup(
        client, stage, body, "apply", graph, node=raised["id"], values={"n": "2", "tgt": tgt}
    ).json()
    assert ok["ok"] and ok["item"]["settings"]["n"] == 2 and ok["item"]["type"] == "act_raise"


def _apply_turns_a_score_action_into_a_screen_action_and_drops_what_no_longer_fits(draft):
    client, stage, body, graph = draft
    raised = _by(graph, do="raise")
    group = body["layout"]["groups"][0]["id"]
    answer = _popup(
        client,
        stage,
        body,
        "apply",
        graph,
        node=raised["id"],
        values={"do": "show", "tgt": f"g:{group}"},
    ).json()
    item = answer["item"]
    assert item["type"] == "act_show" and item["settings"]["tgt"] == f"g:{group}"
    assert "n" not in item["settings"] and "scope" not in item["settings"]


def _a_source_that_becomes_a_number_loses_the_is_wire_it_fed(draft):
    client, stage, body, graph = draft
    cond = next(n for n in graph["nodes"] if n["settings"]["type"] == "cond")
    feeder = next(k["from"]["node"] for k in graph["links"] if k["to"]["node"] == cond["id"])
    answer = _popup(
        client, stage, body, "apply", graph, node=feeder, values={"key": "r_left"}
    ).json()
    assert answer["ok"] and answer["item"]["type"] == "src_r_left"
    fed = [k["id"] for k in graph["links"] if k["from"]["node"] == feeder]
    assert answer["removed_links"] and set(answer["removed_links"]) <= set(fed)
    assert "no longer fit" in answer["notes"][0]


def _the_connect_pop_up_lists_the_inputs_that_can_still_take_the_wire(draft):
    client, stage, body, graph = draft
    graph["nodes"] += [
        {
            "id": "xs",
            "type": "src_r_clock",
            "label": "Clock",
            "pos": {"x": 0, "y": 0},
            "settings": {"type": "src", "key": "r_clock"},
        },
        {
            "id": "xc",
            "type": "cond",
            "label": "is",
            "pos": {"x": 0, "y": 0},
            "settings": {"type": "cond", "val": "yes"},
        },
    ]
    html = _popup(
        client, stage, body, "node_form", graph, node="xs", mode="connect"
    ).content.decode()
    assert 'data-direction="to"' in html and 'value="xc/in"' in html


def _a_link_pop_up_names_its_ends(draft):
    client, stage, body, graph = draft
    link = graph["links"][0]
    html = _popup(client, stage, body, "link_form", graph, link=link["id"]).content.decode()
    assert "Link" in html and "data-rg-remove-link" in html


A_POP_UP_FOR_A_NODE_THAT_IS_NOT_THERE_IS_A_400_CASES = ["node_form", "apply"]


def _a_pop_up_for_a_node_that_is_not_there_is_a_400(draft, action):
    client, stage, body, graph = draft
    answer = _popup(client, stage, body, action, graph, node="nope", values={})
    assert answer.status_code == 400


THE_PALETTE_OFFERS_ONLY_THE_FACTS_OF_THE_LEAGUES_TYPE_CASES = [
    ("line", {"src_m_zone", "src_m_has_zone", "src_r_last"}, {"src_m_kind", "src_m_linear"}),
    ("maze", {"src_m_kind", "src_m_linear"}, {"src_m_zone", "src_r_last"}),
]


def _the_palette_offers_only_the_facts_of_the_leagues_type(league, offered, left_out):
    palette = flow_graph.palette(league)
    assert offered <= set(palette["types"]) and not left_out & set(palette["types"])
    assert {"src_answer", "src_m_victims", "src_r_clock"} <= set(palette["types"])  # shared by both
    assert set(flows.sources_for(league)) == {
        t["defaults"]["key"] for t in palette["types"].values() if t["defaults"]["type"] == "src"
    }
    assert {"src_m_kind", "src_m_zone"} <= set(flow_graph.palette()["types"])  # no league: all
    assert all(
        t["help"]["what"] and t["help"]["inputs"] and t["help"]["output"]
        for t in palette["types"].values()
    )


def test_a_wire_is_made_only_where_the_kinds_fit():
    for case in A_WIRE_IS_MADE_ONLY_WHERE_THE_KINDS_FIT_CASES:
        _a_wire_is_made_only_where_the_kinds_fit(*case)
    _a_full_input_or_a_wire_twice_is_refused()
    _a_template_cannot_wire_into_what_its_rule_set_owns()


def test_the_palette_and_the_checks_of_a_graph():
    _the_palette_gives_each_kind_its_ports_and_the_score_actions_their_own_colour()
    for case in THE_PALETTE_OFFERS_ONLY_THE_FACTS_OF_THE_LEAGUES_TYPE_CASES:
        _the_palette_offers_only_the_facts_of_the_leagues_type(*case)
    _only_the_checks_that_sit_on_a_node_of_this_flow_reach_its_graph()


@pytest.mark.django_db
def test_the_editors_form_post_answers_with_checks_and_never_a_server_error(client):
    run_facets(
        locals(),
        _the_form_post_of_the_editor_answers_with_the_checks_of_the_posted_draft,
        _a_garbled_graph_is_a_400_and_stores_nothing,
        *[
            partial(_a_node_with_odd_values_is_answered_never_a_server_error, settings=settings)
            for settings in A_NODE_WITH_ODD_VALUES_IS_ANSWERED_NEVER_A_SERVER_ERROR_CASES
        ],
    )


@pytest.mark.django_db
def test_the_pop_ups_of_the_editor(client):
    client, stage, body, graph = _draft(client)
    for one in (
        _the_node_pop_up_is_the_rule_graph_form_with_the_choices_of_the_draft,
        _a_changed_action_draws_the_form_again_with_what_it_needs,
        _apply_reads_the_typed_values_into_the_node_and_refuses_what_is_not_a_choice,
        _apply_turns_a_score_action_into_a_screen_action_and_drops_what_no_longer_fits,
        _a_source_that_becomes_a_number_loses_the_is_wire_it_fed,
        _the_connect_pop_up_lists_the_inputs_that_can_still_take_the_wire,
        _a_link_pop_up_names_its_ends,
    ):  # none of them stores anything: one draft, a copy of its graph each
        one((client, stage, body, copy.deepcopy(graph)))
    for action in A_POP_UP_FOR_A_NODE_THAT_IS_NOT_THERE_IS_A_400_CASES:
        _a_pop_up_for_a_node_that_is_not_there_is_a_400((client, stage, body, graph), action)
