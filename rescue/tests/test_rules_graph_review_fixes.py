"""Review fixes of the rule graph editor: a stored 0, wrongly typed settings, the Connect to... list,
the lock, another editor's save and stored version 1 and 2 graphs in the editor and on the Rules page."""

import copy
import json
from unittest import mock

import pytest
from django.urls import reverse

from rescue.rules import library
from rescue.rules.editor_forms import _targets
from rescue.rules.graph import model
from rescue.rules.graph.catalogue import NODE_TYPES, can_connect, new_node, ports_of
from rescue.rules.graph.check import check
from rescue.rules.graph.evaluate import evaluate
from rescue.rules.graph.fields import current_values, read_settings
from rescue.rules.graph.nodes import NODE_FUNCS
from rescue.rules.graph.summary import summaries_json
from rescue.rules.models import content_hash
from rescue.tests.graph_builder import GraphBuilder, set_node
from rescue.tests.test_rules_graph_editor import _editor, _post
from rescue.tests.test_rules_graph_upgrade import V2, as_version_1

pytestmark = pytest.mark.django_db


def test_a_number_of_zero_is_zero_not_missing_and_makes_the_score_zero():
    assert NODE_FUNCS["number"]({"value": "0"}, {}, None)["value"] == 0
    b = GraphBuilder("line", "Zero")
    b.add("five", "number", value="5")
    b.add("zero", "number", value="0")
    b.add("times", "multiply")
    b.add("round", "round")
    b.link("five.value", "times.factors")
    b.link("zero.value", "times.factors")
    b.link("times.out", "round.in")
    b.link("round.out", "final.score")
    assert check(b.graph) == [] and evaluate(b.graph, {}).score == 0
    changed, found = read_settings(model.node(b.graph, "zero"), b.graph, {"value": "0.0"})
    assert found == {} and changed["settings"]["value"] == "0"


def test_a_time_limit_of_zero_is_a_limit():
    assert NODE_FUNCS["time"]({"limit": 0}, {}, 50)["time"] == 0
    assert NODE_FUNCS["time"]({"limit": None}, {}, 50)["time"] == 50


FORGED = [
    ("compare", {"op": []}),
    ("compare", {"op": "sideways"}),
    ("number", {"value": [1]}),
    ("number", {"value": True}),
    ("lookup", {"values": "nope"}),
    ("list", {"fields": "nope"}),
    ("ticks", {"countAs": []}),
    ("count", {"max": "5"}),
    ("capped", {"max": "x"}),
    ("time", {"limit": True}),
]


def _forged(type_, setting):
    b = GraphBuilder("line", "Forged")
    node = new_node(type_, "n")
    node["settings"].update(setting)
    b.graph["nodes"].append(node)
    return b.graph


@pytest.mark.parametrize(("type_", "setting"), FORGED)
def test_a_wrong_typed_setting_is_refused_by_the_check_and_never_raises(type_, setting):
    graph = _forged(type_, setting)
    key = next(iter(setting))
    found = [p for p in check(graph) if p.code == "setting-type"]
    assert found and found[0].nodes == ["n"] and found[0].field == key and key in found[0].message
    # Everything that reads a stored graph tolerates it.
    summaries_json(graph)
    node = graph["nodes"][-1]
    current_values(node, graph)
    read_settings(node, graph, {"label": "x"})
    read_settings(node, graph, {"label": "x", **{k: [{"value": "1"}] for k in setting}})


def test_the_bundled_rule_sets_have_no_setting_type_problem():
    entries = json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
    for entry in entries:
        assert not [p for p in check(entry["definition"]) if p.code == "setting-type"], entry[
            "name"
        ]


@pytest.mark.parametrize(("type_", "setting"), FORGED)
def test_a_forged_graph_is_refused_on_save_and_opens_in_the_pop_up(client, type_, setting):
    _stage, rule_set, url, graph = _editor(client)
    stored = copy.deepcopy(rule_set.definition)
    node = new_node(type_, "forged")
    node["settings"].update(setting)
    graph["nodes"].append(node)
    resp = _post(client, url, graph, "save")
    assert resp.status_code == 400 and "Not saved" in resp.content.decode()
    assert _post(client, url, graph, "node_form", node="forged").status_code == 200
    assert _post(client, url, graph, "check").status_code == 200
    rule_set.refresh_from_db()
    assert rule_set.definition == stored


def _big_graph(n):
    """A chain of ``n - 3`` nodes ending in the final, plus a loose input and a loose sum."""
    b = GraphBuilder("line", "Big")
    b.add("c0", "count", min=0)
    previous = "c0.count"
    for i in range(2, n - 3):
        b.add(f"s{i}", "add")
        b.link(previous, f"s{i}.terms")
        previous = f"s{i}.out"
    b.link(previous, "final.score")
    b.add("loose_in", "count", min=0)
    b.add("loose_out", "add")
    return b.graph


def _offered(graph, node_id):
    node = model.node(graph, node_id)
    return {
        (block["port"].id, value)
        for block in _targets(node, graph)
        for value, _label in block["choices"]
    }


def _by_can_connect(graph, node_id):
    node = model.node(graph, node_id)
    found = set()
    for port in ports_of(node):
        for other in graph["nodes"]:
            for far in ports_of(other):
                if far.dir == port.dir:
                    continue
                args = (
                    (node_id, port.id, other["id"], far.id)
                    if port.dir == "out"
                    else (other["id"], far.id, node_id, port.id)
                )
                if can_connect(graph, *args)[0]:
                    found.add((port.id, f"{other['id']}/{far.id}"))
    return found


def test_the_fast_connect_list_equals_what_can_connect_says_for_every_pair():
    graph = _big_graph(40)
    for extra in NODE_TYPES:
        if extra != "final":
            graph["nodes"].append(new_node(extra, f"x_{extra}"))
    model.node(graph, "x_list")["settings"]["fields"] = [
        {"key": "ok", "kind": "tick"},
        {"key": "n", "kind": "number"},
        {"key": "z", "kind": "choice", "options": [{"key": "a"}, {"key": "b"}]},
    ]
    for node_id in [n["id"] for n in graph["nodes"]]:
        assert _offered(graph, node_id) == _by_can_connect(graph, node_id), node_id


def test_node_form_on_a_399_node_graph_offers_what_can_connect_allows(client):
    _stage, _rule_set, url, _graph = _editor(client)
    graph = _big_graph(399)
    assert len(graph["nodes"]) >= 398
    resp = _post(client, url, graph, "node_form", node="loose_out")
    assert resp.status_code == 200
    assert "loose_in/count" in resp.content.decode()


def test_only_save_and_try_take_the_tournament_lock(client):
    _stage, _rule_set, url, graph = _editor(client)
    with mock.patch("core.archive_views.lock_tournament") as lock:
        for action, extra in (
            ("check", {}),
            ("node_form", {"node": "final"}),
            ("link_form", {"link": "l1"}),
            ("connect", {"from_node": "a", "from_port": "b", "to_node": "c", "to_port": "d"}),
        ):
            _post(client, url, graph, action, **extra)
        assert lock.call_count == 0
        _post(client, url, graph, "save")
        _post(client, url, graph, "try", try_run="")
        assert lock.call_count == 2


def test_the_page_holds_the_stored_hash_and_a_save_after_another_editors_is_refused(client):
    _stage, rule_set, url, graph = _editor(client)
    page = client.get(url).content.decode()
    shown = rule_set.definition
    assert f'name="base_hash" value="{content_hash(shown)}"' in page
    mine = copy.deepcopy(graph)
    set_node(mine, "fx_5.out", value="9")
    theirs = copy.deepcopy(graph)
    set_node(theirs, "fx_5.out", value="7")
    assert _post(client, url, theirs, "save").status_code == 302  # the other editor saved first
    opened_with = content_hash(shown)
    for extra in ({"base_hash": opened_with}, {"base_hash": ""}):
        resp = _post(client, url, mine, "save", **extra)
        assert resp.status_code == 400
        assert "Someone else changed this rule set since you opened it." in resp.content.decode()
    resp = client.post(url, {"action": "save", "graph": json.dumps(mine)})  # no field: refused too
    assert resp.status_code == 400
    rule_set.refresh_from_db()
    assert model.node(rule_set.definition, "fx_5.out")["settings"]["value"] == "7"
    assert _post(client, url, mine, "save").status_code == 302  # reloaded: the new hash works


def test_a_save_after_try_is_still_refused_when_someone_else_saved_in_between(client):
    _stage, rule_set, url, graph = _editor(client)
    opened_with = content_hash(rule_set.definition)  # editor A opens the page
    theirs = copy.deepcopy(graph)
    set_node(theirs, "fx_5.out", value="7")
    assert _post(client, url, theirs, "save").status_code == 302  # editor B saves
    mine = copy.deepcopy(graph)
    set_node(mine, "fx_5.out", value="9")
    tried = _post(client, url, mine, "try", try_run="", base_hash=opened_with)
    assert tried.status_code == 200 and tried.context["base_hash"] == opened_with
    assert f'name="base_hash" value="{opened_with}"' in tried.content.decode()
    refused = _post(client, url, mine, "save", base_hash=tried.context["base_hash"])
    assert refused.status_code == 400
    rule_set.refresh_from_db()
    assert model.node(rule_set.definition, "fx_5.out")["settings"]["value"] == "7"
    broken = copy.deepcopy(mine)
    set_node(broken, "fx_5.out", value="not a number")  # a Try that cannot run keeps it too
    failed = _post(client, url, broken, "try", try_run="", base_hash=opened_with)
    assert failed.status_code == 400 and failed.context["base_hash"] == opened_with


def _stored(rule_set, definition):
    rule_set.definition = definition
    rule_set.save()


@pytest.mark.parametrize("old", [lambda g: g, as_version_1], ids=["version-2", "version-1"])
def test_a_stored_old_graph_opens_converted_in_the_editor_and_shows_its_inputs_on_the_rules_page(
    client, old
):
    stage, rule_set, url, _graph = _editor(client)
    stored = old(V2["Rescue Line 2026"])
    _stored(rule_set, stored)
    converted = model.read(stored)
    assert converted["version"] == 3 and stored["version"] < 3
    resp = client.get(url)
    assert resp.status_code == 200 and "old format" not in resp.content.decode()
    shown = json.loads(resp.context["graph_text"])
    assert shown["version"] == 3 and {n["id"] for n in shown["nodes"]} == {
        n["id"] for n in converted["nodes"]
    }
    assert resp.context["base_hash"] == content_hash(stored)
    assert set(resp.context["rg_data"]["ports"]) == {n["id"] for n in converted["nodes"]}
    first = {}
    for n in converted["nodes"]:
        first.setdefault(n["type"], n["id"])
    for node_id in first.values():  # every kind of converted node opens in its pop-up
        assert _post(client, url, converted, "node_form", node=node_id).status_code == 200, node_id
    assert _post(client, url, converted, "check").status_code == 200
    expected = [n["label"] for n in converted["nodes"] if NODE_TYPES[n["type"]].kind == "input"]
    rules = client.get(
        reverse(
            "rescue:stage_rules",
            kwargs={
                "slug": stage.league.tournament.slug,
                "abbrev": stage.league.abbrev,
                "pk": stage.pk,
            },
        )
    )
    assert rules.status_code == 200
    assert [n["label"] for n in rules.context["inputs"]] == expected and expected
    # Saving the converted graph with a change stores version 3.
    set_node(converted, "fx_5.out", value="6")
    assert _post(client, url, converted, "save").status_code == 302
    rule_set.refresh_from_db()
    assert rule_set.definition["version"] == 3
    assert model.node(rule_set.definition, "fx_5.out")["settings"]["value"] == "6"


def test_the_page_data_carries_the_palette_with_ports_link_types_and_colours(client):
    _stage, _rule_set, url, _graph = _editor(client)
    data = client.get(url).context["rg_data"]
    palette = data["palette"]
    assert palette["groups"] == ["Input", "Numbers", "Compare and choose", "Rows", "Final"]
    assert set(palette["types"]) == set(NODE_TYPES)
    assert palette["types"]["number"]["defaults"] == {"value": "0"}
    assert [p["id"] for p in palette["types"]["final"]["ports"]] == ["score", "raw", "time"]
    assert all({"id", "dir", "type", "label", "min", "max", "shape"} <= set(p)
               for t in palette["types"].values() for p in t["ports"])  # fmt: skip
    assert set(palette["linkTypes"]) == {"number", "yesno"}
    assert all(v["color"].startswith("#") for v in palette["linkTypes"].values())
    assert all(t["color"].startswith("#") for t in palette["types"].values())
    assert {"problems", "ports", "summaries"} <= set(data) and "league" not in data
